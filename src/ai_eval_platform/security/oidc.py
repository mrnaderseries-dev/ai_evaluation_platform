"""OpenID Connect relying party: Authorization Code with PKCE.

The module is deliberately provider-agnostic. It reads the issuer's discovery
document, so a self-hosted Keycloak, a cloud provider or a test stub are the
same thing to the code; only the issuer URL differs. There is no vendor branch
and no hard-coded endpoint.

Validation is explicit rather than delegated to defaults: the signing algorithm
is restricted to an allowlist, the issuer must match exactly, the audience must
contain the client id, ``exp``/``iat`` are required, and the nonce minted for
this login must match. ``PyJWT`` and ``httpx`` are imported lazily so that the
platform still runs without the optional ``oidc`` extra, and fails with a clear
install hint only when OIDC is actually configured.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode

ALLOWED_ALGORITHMS: tuple[str, ...] = ("RS256", "ES256")

DEFAULT_SCOPES: tuple[str, ...] = ("openid", "profile", "email")

DEFAULT_HTTP_TIMEOUT_SECONDS = 5.0

DEFAULT_CACHE_SECONDS = 300.0

_PKCE_VERIFIER_BYTES = 64


class OIDCError(RuntimeError):
    """Base class for OIDC failures safe to surface without token contents."""


class OIDCUnavailable(OIDCError):
    """The optional ``oidc`` extra is not installed."""


class OIDCDiscoveryError(OIDCError):
    """The provider's discovery document is missing or inconsistent."""


class OIDCExchangeError(OIDCError):
    """The authorization code could not be exchanged for an ID token."""


class OIDCTokenError(OIDCError):
    """The ID token failed validation."""


@dataclass(frozen=True)
class OIDCSettings:
    issuer: str
    client_id: str
    redirect_uri: str
    client_secret: str | None = None
    scopes: tuple[str, ...] = DEFAULT_SCOPES
    leeway_seconds: int = 60
    http_timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS
    cache_seconds: float = DEFAULT_CACHE_SECONDS

    def __post_init__(self) -> None:
        issuer = self.issuer.strip().rstrip("/")

        if not issuer:
            raise OIDCError("An OIDC issuer is required.")

        if not issuer.startswith("https://") and not _is_loopback_url(issuer):
            raise OIDCError("The OIDC issuer must use https.")

        if not self.client_id.strip():
            raise OIDCError("An OIDC client id is required.")

        if not self.redirect_uri.startswith(("https://", "http://")):
            raise OIDCError("The OIDC redirect URI must be absolute.")

        if "openid" not in self.scopes:
            raise OIDCError("The 'openid' scope is required.")

        if self.leeway_seconds < 0:
            raise OIDCError("Clock leeway cannot be negative.")

        if self.http_timeout_seconds <= 0 or self.cache_seconds < 0:
            raise OIDCError("OIDC timeouts must be positive.")

    @property
    def normalized_issuer(self) -> str:
        return self.issuer.strip().rstrip("/")


def _is_loopback_url(value: str) -> bool:
    return value.startswith("http://127.0.0.1") or value.startswith("http://localhost")


@dataclass(frozen=True)
class OIDCDiscovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str
    email: str | None = None
    email_verified: bool = False
    display_name: str | None = None
    claims: dict[str, Any] = field(default_factory=dict)


class OIDCProvider(Protocol):
    """Everything the relying party needs from a provider."""

    def discover(self) -> OIDCDiscovery: ...

    def jwks(self, *, refresh: bool = False) -> dict[str, Any]: ...

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> str: ...


def _require_dependencies() -> tuple[Any, Any]:
    try:
        import jwt
    except ImportError as exc:
        raise OIDCUnavailable(
            "OIDC support requires the optional 'oidc' extra: install "
            "ai-eval-platform[oidc]."
        ) from exc

    try:
        import httpx
    except ImportError as exc:
        raise OIDCUnavailable(
            "OIDC support requires the optional 'oidc' extra: install "
            "ai-eval-platform[oidc]."
        ) from exc

    return jwt, httpx


def oidc_dependencies_available() -> bool:
    try:
        _require_dependencies()
    except OIDCUnavailable:
        return False

    return True


def new_state() -> str:
    return secrets.token_urlsafe(32)


def new_nonce() -> str:
    return secrets.token_urlsafe(32)


def new_pkce_verifier() -> str:
    return secrets.token_urlsafe(_PKCE_VERIFIER_BYTES)


def code_challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_authorization_url(
    discovery: OIDCDiscovery,
    settings: OIDCSettings,
    *,
    state: str,
    nonce: str,
    code_challenge: str,
) -> str:
    parameters = {
        "response_type": "code",
        "client_id": settings.client_id,
        "redirect_uri": settings.redirect_uri,
        "scope": " ".join(settings.scopes),
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    separator = "&" if "?" in discovery.authorization_endpoint else "?"
    return f"{discovery.authorization_endpoint}{separator}{urlencode(parameters)}"


def _select_signing_key(jwt: Any, jwks: dict[str, Any], kid: str | None, algorithm: str) -> Any:
    keys = jwks.get("keys")

    if not isinstance(keys, list) or not keys:
        raise OIDCTokenError("The provider published no signing keys.")

    candidates = [
        key for key in keys if isinstance(key, dict) and key.get("use", "sig") == "sig"
    ]

    if kid is not None:
        candidates = [key for key in candidates if key.get("kid") == kid]

    if len(candidates) != 1:
        raise OIDCTokenError("No unique signing key matches the token header.")

    try:
        return jwt.PyJWK(candidates[0], algorithm=algorithm).key
    except Exception as exc:
        raise OIDCTokenError("The matching signing key is unusable.") from exc


def validate_id_token(
    token: str,
    *,
    settings: OIDCSettings,
    discovery: OIDCDiscovery,
    jwks: dict[str, Any],
    expected_nonce: str,
) -> VerifiedIdentity:
    """Validate an ID token and return only the identity attributes we keep."""
    jwt, _ = _require_dependencies()

    if discovery.issuer.rstrip("/") != settings.normalized_issuer:
        raise OIDCDiscoveryError("The discovery document names a different issuer.")

    if not token or not token.strip():
        raise OIDCTokenError("The ID token is empty.")

    try:
        header = jwt.get_unverified_header(token)
    except Exception as exc:
        raise OIDCTokenError("The ID token is not a valid JWT.") from exc

    algorithm = header.get("alg")

    if algorithm not in ALLOWED_ALGORITHMS:
        raise OIDCTokenError("The ID token uses a disallowed signing algorithm.")

    key = _select_signing_key(jwt, jwks, header.get("kid"), algorithm)

    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=list(ALLOWED_ALGORITHMS),
            audience=settings.client_id,
            issuer=settings.normalized_issuer,
            leeway=settings.leeway_seconds,
            options={"require": ["iss", "sub", "aud", "exp", "iat"]},
        )
    except Exception as exc:
        raise OIDCTokenError("The ID token failed validation.") from exc

    if not isinstance(claims, dict):
        raise OIDCTokenError("The ID token payload is not an object.")

    audience = claims.get("aud")

    if isinstance(audience, list) and len(audience) > 1:
        authorized_party = claims.get("azp")

        if authorized_party is not None and authorized_party != settings.client_id:
            raise OIDCTokenError("The ID token was issued to another party.")

    subject = claims.get("sub")

    if not isinstance(subject, str) or not subject.strip():
        raise OIDCTokenError("The ID token has no subject.")

    nonce = claims.get("nonce")

    if not isinstance(nonce, str) or not hmac.compare_digest(nonce, expected_nonce):
        raise OIDCTokenError("The ID token nonce does not match this login.")

    email = claims.get("email")

    if not isinstance(email, str) or not email.strip():
        email = None

    display_name = claims.get("name")

    if not isinstance(display_name, str) or not display_name.strip():
        display_name = None

    return VerifiedIdentity(
        issuer=settings.normalized_issuer,
        subject=subject.strip(),
        email=email.strip().lower() if email else None,
        email_verified=claims.get("email_verified") is True,
        display_name=display_name.strip() if display_name else None,
        claims=claims,
    )


class HttpOIDCProvider:
    """Discovery, JWKS and code exchange over HTTPS, with a bounded cache."""

    def __init__(self, settings: OIDCSettings) -> None:
        self._settings = settings
        self._lock = threading.RLock()
        self._discovery: OIDCDiscovery | None = None
        self._discovery_at = 0.0
        self._jwks: dict[str, Any] | None = None
        self._jwks_at = 0.0

    def _client(self) -> Any:
        _, httpx = _require_dependencies()
        return httpx.Client(
            timeout=self._settings.http_timeout_seconds,
            follow_redirects=False,
        )

    def _fresh(self, cached_at: float) -> bool:
        return time.monotonic() - cached_at < self._settings.cache_seconds

    def discover(self) -> OIDCDiscovery:
        with self._lock:
            if self._discovery is not None and self._fresh(self._discovery_at):
                return self._discovery

            url = f"{self._settings.normalized_issuer}/.well-known/openid-configuration"

            try:
                with self._client() as client:
                    response = client.get(url)
                    response.raise_for_status()
                    payload = response.json()
            except Exception as exc:
                raise OIDCDiscoveryError(
                    "The OIDC discovery document could not be fetched."
                ) from exc

            if not isinstance(payload, dict):
                raise OIDCDiscoveryError("The OIDC discovery document is not an object.")

            issuer = payload.get("issuer")

            if not isinstance(issuer, str) or issuer.rstrip("/") != self._settings.normalized_issuer:
                raise OIDCDiscoveryError("The discovery document names a different issuer.")

            required = ("authorization_endpoint", "token_endpoint", "jwks_uri")

            for name in required:
                value = payload.get(name)

                if not isinstance(value, str) or not value.startswith("https://"):
                    if not _is_loopback_url(str(value)):
                        raise OIDCDiscoveryError(
                            f"The discovery document has no usable {name}."
                        )

            self._discovery = OIDCDiscovery(
                issuer=issuer,
                authorization_endpoint=str(payload["authorization_endpoint"]),
                token_endpoint=str(payload["token_endpoint"]),
                jwks_uri=str(payload["jwks_uri"]),
            )
            self._discovery_at = time.monotonic()
            return self._discovery

    def jwks(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            if not refresh and self._jwks is not None and self._fresh(self._jwks_at):
                return self._jwks

            discovery = self.discover()

            try:
                with self._client() as client:
                    response = client.get(discovery.jwks_uri)
                    response.raise_for_status()
                    payload = response.json()
            except Exception as exc:
                raise OIDCDiscoveryError("The OIDC signing keys could not be fetched.") from exc

            if not isinstance(payload, dict):
                raise OIDCDiscoveryError("The OIDC signing key set is not an object.")

            self._jwks = payload
            self._jwks_at = time.monotonic()
            return payload

    def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> str:
        discovery = self.discover()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self._settings.client_id,
            "code_verifier": code_verifier,
        }

        if self._settings.client_secret:
            form["client_secret"] = self._settings.client_secret

        try:
            with self._client() as client:
                response = client.post(discovery.token_endpoint, data=form)
        except Exception as exc:
            raise OIDCExchangeError("The token endpoint could not be reached.") from exc

        if response.status_code != 200:
            raise OIDCExchangeError(
                f"The token endpoint refused the code (status {response.status_code})."
            )

        try:
            payload = response.json()
        except Exception as exc:
            raise OIDCExchangeError("The token endpoint returned a non-JSON body.") from exc

        id_token = payload.get("id_token") if isinstance(payload, dict) else None

        if not isinstance(id_token, str) or not id_token.strip():
            raise OIDCExchangeError("The token endpoint returned no ID token.")

        return id_token


def verify_with_provider(
    provider: OIDCProvider,
    settings: OIDCSettings,
    token: str,
    *,
    expected_nonce: str,
) -> VerifiedIdentity:
    """Validate a token, refreshing the key set once if the key rotated."""
    discovery = provider.discover()

    try:
        return validate_id_token(
            token,
            settings=settings,
            discovery=discovery,
            jwks=provider.jwks(),
            expected_nonce=expected_nonce,
        )
    except OIDCTokenError:
        return validate_id_token(
            token,
            settings=settings,
            discovery=discovery,
            jwks=provider.jwks(refresh=True),
            expected_nonce=expected_nonce,
        )


__all__ = [
    "ALLOWED_ALGORITHMS",
    "DEFAULT_SCOPES",
    "HttpOIDCProvider",
    "OIDCDiscovery",
    "OIDCDiscoveryError",
    "OIDCError",
    "OIDCExchangeError",
    "OIDCProvider",
    "OIDCSettings",
    "OIDCTokenError",
    "OIDCUnavailable",
    "VerifiedIdentity",
    "build_authorization_url",
    "code_challenge_for",
    "new_nonce",
    "new_pkce_verifier",
    "new_state",
    "oidc_dependencies_available",
    "validate_id_token",
    "verify_with_provider",
]
