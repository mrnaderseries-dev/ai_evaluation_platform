"""Resolve the tenant scope a request is allowed to act on.

The tenant id is never taken on trust. A human session supplies it in the
``X-Tenant-ID`` header, and the value is matched against a membership row before
any repository call. A deployment key is a system credential: it reaches tenant
data only when the operator binds it to exactly one tenant with
``EVAL_API_KEY_TENANT``. A key with no binding is not a wildcard.

Unowned rows (``tenant_id IS NULL``) are legacy data. They are reachable only
through the explicit legacy/development path, never as part of a tenant scope.

Every refusal is deliberately indistinguishable from a missing resource: a
caller who knows another tenant's id learns nothing about whether it exists.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from fastapi import HTTPException, Request
from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from ai_eval_platform.api.security import (
    API_KEY_ENV,
    api_key_from_environment,
    is_authorized,
)
from ai_eval_platform.security.authorization import Permission, has_permission
from ai_eval_platform.security.session import SESSION_COOKIE_NAME, SessionError
from ai_eval_platform.storage.repositories import TenantRepository
from ai_eval_platform.tenancy.service import (
    MembershipNotFoundError,
    TenancyService,
    TenantNotFoundError,
)

TENANT_HEADER = "X-Tenant-ID"
TENANT_KEY_ENV = "EVAL_API_KEY_TENANT"
LEGACY_MODE_ENV = "AI_EVAL_LEGACY_TENANT_MODE"

_NOT_FOUND = "Not found."
_TRUTHY = frozenset({"1", "true", "yes", "on"})

SOURCE_SESSION = "session"
SOURCE_SERVICE = "service-key"
SOURCE_DEVELOPMENT = "development"
SOURCE_LEGACY = "legacy-key"


@dataclass(frozen=True)
class TenantPrincipal:
    """The verified scope of one request, plus how it was established."""

    tenant_id: str | None
    user_id: str | None
    role: str | None
    source: str

    @property
    def unowned(self) -> bool:
        """Whether this principal may touch legacy rows with no owner."""
        return self.tenant_id is None and self.source in (
            SOURCE_DEVELOPMENT,
            SOURCE_LEGACY,
        )

    def require(self, permission: Permission) -> None:
        """Refuse unless the principal carries the permission.

        A development/legacy principal is a deployment operator working on
        unowned rows; it has no tenant role and is allowed only because there is
        no tenant data in scope. A service key bound to a tenant carries every
        permission inside that one tenant.
        """
        if self.source in (SOURCE_DEVELOPMENT, SOURCE_LEGACY):
            return

        if self.source == SOURCE_SERVICE:
            return

        if not has_permission(self.role, permission):
            raise HTTPException(status_code=403, detail="Forbidden.")

    def filter_for(self, column: ColumnElement[str]) -> ColumnElement[bool]:
        """A SQL predicate that cannot widen beyond this principal's scope."""
        if self.tenant_id is None:
            return column.is_(None)

        return column == self.tenant_id


def _legacy_mode_enabled(environ: dict[str, str] | None = None) -> bool:
    resolved = os.environ if environ is None else environ
    return resolved.get(LEGACY_MODE_ENV, "").strip().lower() in _TRUTHY


def _bound_tenant(environ: dict[str, str] | None = None) -> str | None:
    resolved = os.environ if environ is None else environ
    value = resolved.get(TENANT_KEY_ENV, "").strip()
    return value or None


def _required_header(request: Request) -> str:
    value = (request.headers.get(TENANT_HEADER) or "").strip()

    if not value:
        raise HTTPException(
            status_code=400,
            detail=f"{TENANT_HEADER} header is required.",
        )

    return value


def _tenant_exists(session: Session, tenant_id: str) -> bool:
    tenant = TenantRepository(session).get(tenant_id)
    return tenant is not None and tenant.status == "active"


def _session_principal(request: Request, session: Session) -> TenantPrincipal | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)

    if not token:
        return None

    try:
        auth_session, user = TenancyService(session).resolve_session(token)
    except SessionError:
        raise HTTPException(
            status_code=401, detail="Authentication required."
        ) from None

    tenant_id = _required_header(request)

    try:
        scope = TenancyService(session).resolve_scope(tenant_id, user.user_id)
    except (TenantNotFoundError, MembershipNotFoundError):
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from None

    return TenantPrincipal(
        tenant_id=scope.tenant_id,
        user_id=scope.user_id,
        role=scope.role,
        source=SOURCE_SESSION,
    )


def tenant_principal(request: Request, session: Session) -> TenantPrincipal:
    """Resolve the request's scope, or raise the appropriate refusal."""
    session_scope = _session_principal(request, session)

    if session_scope is not None:
        return session_scope

    configured_key = api_key_from_environment()

    if configured_key is not None:
        if not is_authorized(request.headers.get("authorization"), configured_key):
            raise HTTPException(
                status_code=401, detail="Authentication required."
            )

        binding = _bound_tenant()

        if binding is None:
            if not _legacy_mode_enabled():
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "This deployment credential is not bound to a tenant; "
                        f"set {TENANT_KEY_ENV}."
                    ),
                )

            return TenantPrincipal(
                tenant_id=None,
                user_id=None,
                role=None,
                source=SOURCE_LEGACY,
            )

        requested = _required_header(request)

        if requested != binding or not _tenant_exists(session, binding):
            raise HTTPException(status_code=404, detail=_NOT_FOUND)

        return TenantPrincipal(
            tenant_id=binding,
            user_id=None,
            role=None,
            source=SOURCE_SERVICE,
        )

    if getattr(request.app.state, "identity_runtime", None) is not None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    return TenantPrincipal(
        tenant_id=None,
        user_id=None,
        role=None,
        source=SOURCE_DEVELOPMENT,
    )


def require_tenant_match(principal: TenantPrincipal, tenant_id: str | None) -> None:
    """Refuse a child or parent record that belongs to another scope."""
    if principal.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)


__all__ = [
    "LEGACY_MODE_ENV",
    "SOURCE_DEVELOPMENT",
    "SOURCE_LEGACY",
    "SOURCE_SERVICE",
    "SOURCE_SESSION",
    "TENANT_HEADER",
    "TENANT_KEY_ENV",
    "TenantPrincipal",
    "require_tenant_match",
    "tenant_principal",
]
