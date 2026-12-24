"""Human login routes: Authorization Code with PKCE and an opaque session.

The deployment credential is a separate path. Nothing here reads
``EVAL_API_KEY``, and a successful login grants no tenant membership: the user
is mapped to a local account and then sees only the tenants where a membership
row already exists.

State, nonce and the PKCE verifier are stored server-side for one short-lived
attempt. The callback compares the attempt with its browser-bound cookie, so a
login started in one browser cannot be completed with another browser's code.
"""

from __future__ import annotations

import logging
from collections.abc import Generator
from dataclasses import dataclass
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ai_eval_platform.api.models import CurrentUserResponse, MembershipSummary
from ai_eval_platform.infrastructure.config import IdentitySettings, load_identity_settings
from ai_eval_platform.security.audit import DeniedAttemptAuditWriter
from ai_eval_platform.security.oidc import (
    HttpOIDCProvider,
    OIDCProvider,
    OIDCSettings,
    OIDCUnavailable,
    build_authorization_url,
    code_challenge_for,
    new_nonce,
    new_pkce_verifier,
    new_state,
    oidc_dependencies_available,
    verify_with_provider,
)
from ai_eval_platform.security.session import (
    OIDC_ATTEMPT_COOKIE_NAME,
    SessionError,
    SessionPolicy,
    cookie_parameters,
    hash_token,
    utc_now,
)
from ai_eval_platform.storage.models import OIDCLoginAttempt, OIDCIdentity, User, UserSession
from ai_eval_platform.storage.postgres import session_scope
from ai_eval_platform.storage.repositories import (
    LoginAttemptRepository,
    OIDCIdentityRepository,
    TenantRepository,
)
from ai_eval_platform.tenancy.context import Actor, ACTOR_ANONYMOUS
from ai_eval_platform.tenancy.service import TenancyService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

LOGIN_ATTEMPT_TTL_SECONDS = 600

LOGIN_FAILED = "auth.login_failed"

DEFAULT_AFTER_LOGIN_PATH = "/health/live"

UNCONFIGURED_DETAIL = (
    "OIDC is not configured (AI_EVAL_OIDC_ISSUER, AI_EVAL_OIDC_CLIENT_ID and "
    "AI_EVAL_OIDC_REDIRECT_URI are unset)."
)


@dataclass(frozen=True)
class IdentityRuntime:
    settings: OIDCSettings
    provider: OIDCProvider
    session_policy: SessionPolicy
    invitation_ttl_seconds: int = 604800


def build_identity_runtime(config: IdentitySettings) -> IdentityRuntime:
    if not oidc_dependencies_available():
        raise OIDCUnavailable(
            "OIDC is configured but the optional 'oidc' extra is not installed."
        )

    return IdentityRuntime(
        settings=config.oidc,
        provider=HttpOIDCProvider(config.oidc),
        session_policy=config.session,
        invitation_ttl_seconds=config.invitation_ttl_seconds,
    )


def runtime_from_environment() -> IdentityRuntime | None:
    config = load_identity_settings()

    if config is None:
        return None

    return build_identity_runtime(config)


def db_session() -> Generator[Session, None, None]:
    with session_scope() as session:
        yield session


def tenancy_service(session: Session = Depends(db_session)) -> TenancyService:
    return TenancyService(session)


def denied_audit() -> DeniedAttemptAuditWriter:
    return DeniedAttemptAuditWriter()


def identity_runtime(request: Request) -> IdentityRuntime:
    runtime = getattr(request.app.state, "identity_runtime", None)

    if runtime is None:
        raise HTTPException(status_code=503, detail=UNCONFIGURED_DETAIL)

    return runtime


@dataclass(frozen=True)
class AuthenticatedRequest:
    db: Session
    service: TenancyService
    auth_session: UserSession
    user: User
    identity: OIDCIdentity | None
    runtime: IdentityRuntime


def current_identity(
    request: Request,
    session: Session = Depends(db_session),
    service: TenancyService = Depends(tenancy_service),
    runtime: IdentityRuntime = Depends(identity_runtime),
) -> AuthenticatedRequest:
    token = request.cookies.get(runtime.session_policy.cookie_name)

    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")

    try:
        auth_session, user = service.resolve_session(token)
    except SessionError:
        raise HTTPException(status_code=401, detail="Authentication required.") from None

    return AuthenticatedRequest(
        db=session,
        service=service,
        auth_session=auth_session,
        user=user,
        identity=OIDCIdentityRepository(session).get_by_user(user.user_id),
        runtime=runtime,
    )


def set_session_cookie(response: Response, token: str, policy: SessionPolicy) -> None:
    response.set_cookie(
        value=token,
        max_age=policy.ttl_seconds,
        **cookie_parameters(policy),
    )


def safe_return_path(value: str | None) -> str | None:
    if not value:
        return None

    candidate = value.strip()

    if not candidate.startswith("/") or candidate.startswith("//"):
        return None

    if "\\" in candidate or "\r" in candidate or "\n" in candidate:
        return None

    return candidate[:1024]


def _fail_login(
    denied: DeniedAttemptAuditWriter,
    reason: str,
) -> HTTPException:
    denied.record(
        action=LOGIN_FAILED,
        actor=Actor(actor_type=ACTOR_ANONYMOUS),
        detail={"reason": reason},
    )
    return HTTPException(status_code=401, detail="Login failed.")


@router.get("/login")
def login(
    request: Request,
    redirect: str | None = Query(default=None, max_length=1024),
    session: Session = Depends(db_session),
    runtime: IdentityRuntime = Depends(identity_runtime),
) -> Response:
    discovery = runtime.provider.discover()
    state = new_state()
    nonce = new_nonce()
    verifier = new_pkce_verifier()
    attempt = LoginAttemptRepository(session).add(
        OIDCLoginAttempt(
            state_hash=hash_token(state),
            nonce=nonce,
            code_verifier=verifier,
            redirect_uri=runtime.settings.redirect_uri,
            return_path=safe_return_path(redirect),
            expires_at=utc_now() + timedelta(seconds=LOGIN_ATTEMPT_TTL_SECONDS),
        )
    )
    url = build_authorization_url(
        discovery,
        runtime.settings,
        state=state,
        nonce=nonce,
        code_challenge=code_challenge_for(verifier),
    )
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        OIDC_ATTEMPT_COOKIE_NAME,
        attempt.attempt_id,
        max_age=LOGIN_ATTEMPT_TTL_SECONDS,
        httponly=True,
        secure=runtime.session_policy.cookie_secure,
        samesite="lax",
        path="/auth",
    )
    return response


@router.get("/callback")
def callback(
    request: Request,
    code: str = Query(min_length=1, max_length=4096),
    state: str = Query(min_length=1, max_length=512),
    session: Session = Depends(db_session),
    service: TenancyService = Depends(tenancy_service),
    denied: DeniedAttemptAuditWriter = Depends(denied_audit),
    runtime: IdentityRuntime = Depends(identity_runtime),
) -> Response:
    try:
        state_hash = hash_token(state)
    except SessionError:
        raise _fail_login(denied, "malformed_state") from None

    attempt = LoginAttemptRepository(session).get_by_state_hash(
        state_hash, for_update=True
    )
    browser_attempt = request.cookies.get(OIDC_ATTEMPT_COOKIE_NAME)

    if attempt is None or browser_attempt != attempt.attempt_id:
        raise _fail_login(denied, "state_mismatch")

    if attempt.consumed_at is not None:
        raise _fail_login(denied, "state_replayed")

    expiry = attempt.expires_at

    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=utc_now().tzinfo)

    if expiry <= utc_now():
        raise _fail_login(denied, "state_expired")

    try:
        id_token = runtime.provider.exchange_code(
            code=code,
            code_verifier=attempt.code_verifier,
            redirect_uri=attempt.redirect_uri,
        )
        verified = verify_with_provider(
            runtime.provider,
            runtime.settings,
            id_token,
            expected_nonce=attempt.nonce,
        )
    except Exception:
        logger.warning("oidc_callback_failed stage=token")
        raise _fail_login(denied, "token_rejected") from None

    try:
        user, identity = service.authenticate_identity(verified)
        token, _ = service.issue_session(
            user=user,
            identity=identity,
            policy=runtime.session_policy,
        )
    except Exception:
        logger.warning("oidc_callback_failed stage=identity")
        raise _fail_login(denied, "identity_rejected") from None

    attempt.consumed_at = utc_now()
    response = RedirectResponse(
        attempt.return_path or DEFAULT_AFTER_LOGIN_PATH,
        status_code=303,
    )
    set_session_cookie(response, token, runtime.session_policy)
    response.delete_cookie(
        OIDC_ATTEMPT_COOKIE_NAME,
        path="/auth",
        httponly=True,
        secure=runtime.session_policy.cookie_secure,
        samesite="lax",
    )
    return response


@router.get("/me", response_model=CurrentUserResponse)
def me(auth: AuthenticatedRequest = Depends(current_identity)) -> CurrentUserResponse:
    tenants = TenantRepository(auth.db)
    summaries: list[MembershipSummary] = []

    for membership in auth.service.memberships_for_user(auth.user.user_id):
        tenant = tenants.get(membership.tenant_id)

        if tenant is None:
            continue

        summaries.append(
            MembershipSummary(
                tenant_id=tenant.tenant_id,
                tenant_slug=tenant.slug,
                tenant_name=tenant.name,
                role=membership.role,
                status=membership.status,
            )
        )

    return CurrentUserResponse(
        user_id=auth.user.user_id,
        display_name=auth.user.display_name,
        email=auth.identity.email if auth.identity else None,
        memberships=summaries,
    )


@router.post("/logout", status_code=204)
def logout(auth: AuthenticatedRequest = Depends(current_identity)) -> Response:
    auth.service.revoke_session(auth.auth_session, auth.user)
    response = Response(status_code=204)
    response.delete_cookie(auth.runtime.session_policy.cookie_name, path="/")
    return response


__all__ = [
    "AuthenticatedRequest",
    "DEFAULT_AFTER_LOGIN_PATH",
    "IdentityRuntime",
    "build_identity_runtime",
    "current_identity",
    "db_session",
    "denied_audit",
    "identity_runtime",
    "router",
    "runtime_from_environment",
    "safe_return_path",
    "set_session_cookie",
    "tenancy_service",
]

