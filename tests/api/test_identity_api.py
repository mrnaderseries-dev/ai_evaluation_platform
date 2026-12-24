"""Login, session and membership routes with a local OIDC stub.

The stub implements only the provider protocol: discovery, JWKS and code
exchange. No network is used, so the flow can be tested without an external
identity provider, and the tokens are signed with a throwaway key.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from ai_eval_platform.api.auth_routes import (
    IdentityRuntime,
    db_session,
    denied_audit,
    tenancy_service,
)
from ai_eval_platform.api.main import create_app
from ai_eval_platform.api.security import API_KEY_ENV
from ai_eval_platform.security.audit import DeniedAttemptAuditWriter
from ai_eval_platform.security.oidc import OIDCDiscovery, OIDCSettings
from ai_eval_platform.security.session import (
    OIDC_ATTEMPT_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SessionPolicy,
    hash_token,
)
from ai_eval_platform.storage.models import (
    Base,
    OIDCIdentity,
    OIDCLoginAttempt,
    SecurityAuditEvent,
    User,
)
from ai_eval_platform.storage.repositories import OIDCIdentityRepository
from ai_eval_platform.tenancy.service import TenancyService

ISSUER = "https://idp.example.test"
CLIENT_ID = "ai-eval-client"
REDIRECT_URI = "http://testserver/auth/callback"
TENANT_OWNER = "user-owner"
TENANT_ADMIN = "user-admin"
TENANT_VIEWER = "user-viewer"
OUTSIDER = "user-outsider"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key()))
PUBLIC_JWK.update({"kid": "key-1", "use": "sig", "alg": "RS256"})
JWKS = {"keys": [PUBLIC_JWK]}

DISCOVERY = OIDCDiscovery(
    issuer=ISSUER,
    authorization_endpoint=f"{ISSUER}/authorize",
    token_endpoint=f"{ISSUER}/token",
    jwks_uri=f"{ISSUER}/jwks",
)

SETTINGS = OIDCSettings(
    issuer=ISSUER,
    client_id=CLIENT_ID,
    redirect_uri=REDIRECT_URI,
    leeway_seconds=0,
)


class StubProvider:
    def __init__(self) -> None:
        self.id_token: str | None = None
        self.exchanges = 0

    def discover(self):
        return DISCOVERY

    def jwks(self, *, refresh: bool = False):
        return JWKS

    def exchange_code(self, *, code, code_verifier, redirect_uri):
        self.exchanges += 1
        return self.id_token or ""


def sign_identity(*, subject: str, nonce: str, email: str, name: str = "Person") -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "iss": ISSUER,
        "sub": subject,
        "aud": CLIENT_ID,
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "iat": int(now.timestamp()),
        "nonce": nonce,
        "email": email,
        "email_verified": True,
        "name": name,
    }
    return jwt.encode(payload, PRIVATE_KEY, algorithm="RS256", headers={"kid": "key-1"})


@pytest.fixture()
def engine(tmp_path):
    eng = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'identity.db'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(eng)

    try:
        yield eng
    finally:
        eng.dispose()


@contextmanager
def unit_of_work(engine):
    with Session(engine, expire_on_commit=False, autoflush=False) as db:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def session_factory(engine):
    def factory():
        with unit_of_work(engine) as db:
            yield db

    return factory


@pytest.fixture()
def provider():
    return StubProvider()


@pytest.fixture()
def runtime(provider):
    return IdentityRuntime(
        settings=SETTINGS,
        provider=provider,
        session_policy=SessionPolicy(ttl_seconds=600, cookie_secure=False),
    )


@pytest.fixture()
def client(engine, runtime, monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    application = create_app()
    application.state.identity_runtime = runtime

    factory = session_factory(engine)
    writer = DeniedAttemptAuditWriter(lambda: unit_of_work(engine))

    application.dependency_overrides[db_session] = factory
    application.dependency_overrides[denied_audit] = lambda: writer

    def service_override(db: Session = Depends(db_session)):
        return TenancyService(db, denied_writer=writer)

    application.dependency_overrides[tenancy_service] = service_override

    yield TestClient(application)


@pytest.fixture()
def seeded(engine):
    with Session(engine) as db:
        for user_id, email in (
            (TENANT_OWNER, "owner@example.test"),
            (TENANT_ADMIN, "admin@example.test"),
            (TENANT_VIEWER, "viewer@example.test"),
            (OUTSIDER, "outsider@example.test"),
        ):
            db.add(User(user_id=user_id, display_name=user_id, status="active"))
            db.add(
                OIDCIdentity(
                    identity_id=f"identity-{user_id}",
                    user_id=user_id,
                    issuer=ISSUER,
                    subject=f"subject-{user_id}",
                    email=email,
                    email_verified=True,
                )
            )

        db.commit()

        tenant = TenancyService(db).create_tenant(
            slug="acme", name="ACME", owner_user_id=TENANT_OWNER
        )
        db.commit()
        tenant_id = tenant.tenant_id

    return tenant_id


def login(client, provider, engine, *, subject: str, email: str) -> str:
    response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302

    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]

    with Session(engine) as db:
        attempt = db.scalar(
            select(OIDCLoginAttempt).where(
                OIDCLoginAttempt.state_hash == hash_token(state)
            )
        )
        nonce = attempt.nonce

    provider.id_token = sign_identity(subject=subject, nonce=nonce, email=email)
    callback = client.get(
        f"/auth/callback?code=code-1&state={state}",
        follow_redirects=False,
    )
    assert callback.status_code == 303
    return state


def seed_session(client, engine, user_id: str) -> None:
    with Session(engine) as db:
        user = db.get(User, user_id)
        identity = OIDCIdentityRepository(db).get_by_user(user_id)
        token, _ = TenancyService(db).issue_session(
            user=user,
            identity=identity,
            policy=SessionPolicy(ttl_seconds=600, cookie_secure=False),
        )
        db.commit()

    client.cookies.set(SESSION_COOKIE_NAME, token, path="/")


def make_member(engine, tenant_id: str, user_id: str, role: str) -> None:
    with Session(engine) as db:
        service = TenancyService(db)
        scope = service.resolve_scope(tenant_id, TENANT_OWNER)
        grant = service.invite(
            tenant_id=tenant_id,
            scope=scope,
            email=f"{user_id.split('-')[-1]}@example.test",
            role=role,
        )
        service.accept_invitation(token=grant.token, user_id=user_id)
        db.commit()


def test_login_redirects_with_pkce_state_and_nonce(client, engine):
    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["scope"] == ["openid profile email"]
    assert query["state"][0]
    assert query["nonce"][0]
    assert client.cookies.get(OIDC_ATTEMPT_COOKIE_NAME)
    assert client.cookies.get(SESSION_COOKIE_NAME) is None

    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(OIDCLoginAttempt)) == 1


def test_callback_maps_identity_but_grants_no_membership(
    client, provider, engine, seeded
):
    login(
        client,
        provider,
        engine,
        subject="subject-new",
        email="new@example.test",
    )

    assert client.cookies.get(SESSION_COOKIE_NAME)
    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["memberships"] == []

    tenants = client.get("/tenants")
    assert tenants.status_code == 200
    assert tenants.json() == []

    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(User)) == 5


def test_signing_in_twice_reuses_the_local_user(
    client, provider, engine, seeded
):
    for _ in range(2):
        client.cookies.clear()
        login(
            client,
            provider,
            engine,
            subject="subject-new",
            email="new@example.test",
        )

    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(User)) == 5
        assert db.scalar(select(func.count()).select_from(OIDCIdentity)) == 5


def test_callback_requires_the_attempt_cookie(client, provider, engine, seeded):
    response = client.get("/auth/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]

    with Session(engine) as db:
        attempt = db.scalar(
            select(OIDCLoginAttempt).where(
                OIDCLoginAttempt.state_hash == hash_token(state)
            )
        )
        nonce = attempt.nonce

    provider.id_token = sign_identity(
        subject="subject-new", nonce=nonce, email="new@example.test"
    )
    client.cookies.clear()
    callback = client.get(
        f"/auth/callback?code=code-1&state={state}",
        follow_redirects=False,
    )

    assert callback.status_code == 401
    assert client.cookies.get(SESSION_COOKIE_NAME) is None


def test_callback_cannot_be_replayed(client, provider, engine, seeded):
    state = login(
        client, provider, engine, subject="subject-new", email="new@example.test"
    )

    with Session(engine) as db:
        attempt = db.scalar(
            select(OIDCLoginAttempt).where(
                OIDCLoginAttempt.state_hash == hash_token(state)
            )
        )
        attempt_id = attempt.attempt_id

    client.cookies.set(OIDC_ATTEMPT_COOKIE_NAME, attempt_id, path="/auth")
    replay = client.get(
        f"/auth/callback?code=code-1&state={state}",
        follow_redirects=False,
    )

    assert replay.status_code == 401


def test_a_wrong_nonce_is_rejected(client, provider, engine, seeded):
    response = client.get("/auth/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    provider.id_token = sign_identity(
        subject="subject-new", nonce="a-different-nonce", email="new@example.test"
    )

    callback = client.get(
        f"/auth/callback?code=code-1&state={state}",
        follow_redirects=False,
    )

    assert callback.status_code == 401
    assert client.cookies.get(SESSION_COOKIE_NAME) is None


def test_unauthenticated_requests_are_refused(client):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/tenants").status_code == 401


def test_foreign_tenant_is_reported_as_missing(client, engine, seeded):
    seed_session(client, engine, OUTSIDER)

    response = client.get(f"/tenants/{seeded}/members")

    assert response.status_code == 404


def test_viewer_cannot_invite_and_the_denial_is_audited(client, engine, seeded):
    make_member(engine, seeded, TENANT_VIEWER, "viewer")
    seed_session(client, engine, TENANT_VIEWER)

    response = client.post(
        f"/tenants/{seeded}/invitations",
        json={"email": "someone@example.test", "role": "viewer"},
    )

    assert response.status_code == 403

    with Session(engine) as db:
        denial = db.scalar(
            select(SecurityAuditEvent).where(
                SecurityAuditEvent.outcome == "denied",
                SecurityAuditEvent.action == "membership.invite",
            )
        )
        assert denial is not None
        assert denial.tenant_id == seeded


def test_admin_cannot_promote_anyone_to_owner(client, engine, seeded):
    make_member(engine, seeded, TENANT_ADMIN, "admin")
    make_member(engine, seeded, TENANT_VIEWER, "viewer")
    seed_session(client, engine, TENANT_ADMIN)

    response = client.patch(
        f"/tenants/{seeded}/members/{TENANT_VIEWER}",
        json={"role": "owner"},
    )

    assert response.status_code == 403


def test_owner_invites_a_member_who_accepts(client, engine, seeded):
    seed_session(client, engine, TENANT_OWNER)

    invitation = client.post(
        f"/tenants/{seeded}/invitations",
        json={"email": "outsider@example.test", "role": "editor"},
    )
    assert invitation.status_code == 201
    token = invitation.json()["token"]

    client.cookies.clear()
    seed_session(client, engine, OUTSIDER)
    accepted = client.post(f"/tenants/invitations/accept?token={token}")
    assert accepted.status_code == 200
    assert accepted.json()["role"] == "editor"

    members = client.get(f"/tenants/{seeded}/members")
    assert members.status_code == 200
    assert {member["user_id"] for member in members.json()} == {
        TENANT_OWNER,
        OUTSIDER,
    }


def test_the_last_owner_cannot_remove_themselves(client, engine, seeded):
    seed_session(client, engine, TENANT_OWNER)

    response = client.delete(f"/tenants/{seeded}/members/{TENANT_OWNER}")

    assert response.status_code == 409


def test_logout_revokes_the_session(client, engine, seeded):
    seed_session(client, engine, OUTSIDER)

    assert client.get("/auth/me").status_code == 200
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/auth/me").status_code == 401


def test_the_key_gate_accepts_a_session_only_on_session_paths(
    client, engine, seeded, monkeypatch
):
    monkeypatch.setenv(API_KEY_ENV, "deployment-key")

    seed_session(client, engine, TENANT_OWNER)
    assert client.get("/tenants").status_code == 200

    assert client.get("/outbox/backlog").status_code == 401

    client.cookies.clear()
    assert client.get("/tenants").status_code == 401

    client.cookies.set(SESSION_COOKIE_NAME, "not-a-real-token", path="/")
    assert client.get("/outbox/backlog").status_code == 401


def test_login_stays_reachable_when_a_key_is_configured(client, monkeypatch):
    monkeypatch.setenv(API_KEY_ENV, "deployment-key")

    response = client.get("/auth/login", follow_redirects=False)

    assert response.status_code == 302
