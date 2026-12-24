"""ID-token validation with a locally generated key and a stub provider.

No network and no external identity provider: the test signs tokens with a
throwaway RSA key, publishes the matching JWKS, and exercises every rejection
path the relying party must have.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from ai_eval_platform.security.oidc import (
    OIDCDiscovery,
    OIDCDiscoveryError,
    OIDCError,
    OIDCSettings,
    OIDCTokenError,
    build_authorization_url,
    code_challenge_for,
    validate_id_token,
    verify_with_provider,
)

ISSUER = "https://idp.example.test"
CLIENT_ID = "ai-eval-client"
REDIRECT_URI = "https://api.example.test/auth/callback"
NONCE = "nonce-for-this-login"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk_for(key, kid: str) -> dict:
    payload = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    payload.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return payload


JWKS = {"keys": [jwk_for(PRIVATE_KEY, "key-1")]}

DISCOVERY = OIDCDiscovery(
    issuer=ISSUER,
    authorization_endpoint=f"{ISSUER}/auth",
    token_endpoint=f"{ISSUER}/token",
    jwks_uri=f"{ISSUER}/jwks",
)

SETTINGS = OIDCSettings(
    issuer=ISSUER,
    client_id=CLIENT_ID,
    redirect_uri=REDIRECT_URI,
    leeway_seconds=0,
)


def claims(**overrides) -> dict:
    now = datetime.now(timezone.utc)
    payload = {
        "iss": ISSUER,
        "sub": "subject-1",
        "aud": CLIENT_ID,
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "iat": int(now.timestamp()),
        "nonce": NONCE,
        "email": "Person@Example.test",
        "email_verified": True,
        "name": "Person",
    }
    payload.update(overrides)
    return payload


def sign(payload: dict, *, key=PRIVATE_KEY, kid: str = "key-1", algorithm: str = "RS256") -> str:
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": kid})


def check(token: str, *, nonce: str = NONCE, jwks=None):
    return validate_id_token(
        token,
        settings=SETTINGS,
        discovery=DISCOVERY,
        jwks=JWKS if jwks is None else jwks,
        expected_nonce=nonce,
    )


def test_a_valid_token_yields_the_identity_attributes():
    identity = check(sign(claims()))

    assert identity.issuer == ISSUER
    assert identity.subject == "subject-1"
    assert identity.email == "person@example.test"
    assert identity.email_verified is True
    assert identity.display_name == "Person"


def test_unverified_email_is_recorded_as_unverified():
    identity = check(sign(claims(email_verified=False)))

    assert identity.email_verified is False


@pytest.mark.parametrize(
    "payload",
    [
        claims(iss="https://other.example.test"),
        claims(aud="another-client"),
        claims(nonce="a-different-nonce"),
        claims(exp=int((datetime.now(timezone.utc) - timedelta(minutes=5)).timestamp())),
    ],
    ids=["issuer", "audience", "nonce", "expired"],
)
def test_wrong_claims_are_rejected(payload):
    with pytest.raises(OIDCTokenError):
        check(sign(payload))


def test_a_token_signed_by_another_key_is_rejected():
    with pytest.raises(OIDCTokenError):
        check(sign(claims(), key=OTHER_KEY, kid="key-1"))


def test_a_disallowed_algorithm_is_rejected():
    token = jwt.encode(claims(), "shared-secret-shared-secret-shared-secret", algorithm="HS256", headers={"kid": "key-1"})

    with pytest.raises(OIDCTokenError):
        check(token)


def test_unknown_key_id_is_rejected():
    with pytest.raises(OIDCTokenError):
        check(sign(claims(), kid="key-unknown"))


def test_discovery_issuer_must_match_configuration():
    mismatched = OIDCDiscovery(
        issuer="https://other.example.test",
        authorization_endpoint=DISCOVERY.authorization_endpoint,
        token_endpoint=DISCOVERY.token_endpoint,
        jwks_uri=DISCOVERY.jwks_uri,
    )

    with pytest.raises(OIDCDiscoveryError):
        validate_id_token(
            sign(claims()),
            settings=SETTINGS,
            discovery=mismatched,
            jwks=JWKS,
            expected_nonce=NONCE,
        )


def test_pkce_challenge_matches_the_rfc_vector():
    challenge = code_challenge_for("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")

    assert challenge == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_authorization_url_carries_pkce_state_and_nonce():
    url = build_authorization_url(
        DISCOVERY,
        SETTINGS,
        state="state-1",
        nonce="nonce-1",
        code_challenge="challenge-1",
    )
    query = parse_qs(urlparse(url).query)

    assert url.startswith(f"{ISSUER}/auth?")
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["state"] == ["state-1"]
    assert query["nonce"] == ["nonce-1"]
    assert query["code_challenge"] == ["challenge-1"]
    assert query["code_challenge_method"] == ["S256"]
    assert "openid" in query["scope"][0]


@pytest.mark.parametrize(
    "overrides",
    [
        {"issuer": "http://idp.example.test"},
        {"client_id": ""},
        {"redirect_uri": "callback"},
        {"scopes": ("profile",)},
        {"leeway_seconds": -1},
    ],
)
def test_insecure_settings_are_refused(overrides):
    values = {
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
    }
    values.update(overrides)

    with pytest.raises(OIDCError):
        OIDCSettings(**values)


class StubProvider:
    def __init__(self, *, discovery=DISCOVERY, jwks=JWKS, stale=None) -> None:
        self.discovery = discovery
        self.key_set = jwks
        self.stale_key_set = stale
        self.refreshed = 0
        self.id_token: str | None = None

    def discover(self):
        return self.discovery

    def jwks(self, *, refresh: bool = False):
        if refresh:
            self.refreshed += 1
            return self.key_set

        return self.stale_key_set if self.stale_key_set is not None else self.key_set

    def exchange_code(self, *, code, code_verifier, redirect_uri):
        assert code and code_verifier and redirect_uri
        return self.id_token or ""


def test_rotation_refreshes_the_key_set_once():
    rotated = {"keys": [jwk_for(OTHER_KEY, "key-2")]}
    provider = StubProvider(jwks=rotated, stale=JWKS)
    token = sign(claims(), key=OTHER_KEY, kid="key-2")

    identity = verify_with_provider(provider, SETTINGS, token, expected_nonce=NONCE)

    assert identity.subject == "subject-1"
    assert provider.refreshed == 1
