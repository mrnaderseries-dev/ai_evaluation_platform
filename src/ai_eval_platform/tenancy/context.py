"""Explicit data scopes.

A scope is a value, not ambient state. There is no global tenant variable and
no request-scoped context variable that a helper could read implicitly: a
function that needs a tenant must be given one, and a repository that was not
given a tenant scope cannot answer tenant-owned queries at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Union

ROLES: tuple[str, ...] = ("owner", "admin", "editor", "viewer")

ACTOR_USER = "user"
ACTOR_SYSTEM = "system"
ACTOR_ANONYMOUS = "anonymous"


class ScopeError(ValueError):
    """A scope cannot authorise the operation being attempted."""


@dataclass(frozen=True)
class Actor:
    """Who is making the request, separate from what they may reach."""

    actor_type: str
    actor_id: str | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        if self.actor_type not in (ACTOR_USER, ACTOR_SYSTEM, ACTOR_ANONYMOUS):
            raise ScopeError(f"Unknown actor type: {self.actor_type!r}.")

        if self.actor_type == ACTOR_USER and not self.actor_id:
            raise ScopeError("A user actor requires an actor_id.")


@dataclass(frozen=True)
class TenantScope:
    """One verified membership. ``tenant_id`` came from a database row."""

    tenant_id: str
    user_id: str
    role: str
    actor: Actor

    def __post_init__(self) -> None:
        if not self.tenant_id:
            raise ScopeError("A tenant scope requires a tenant_id.")

        if not self.user_id:
            raise ScopeError("A tenant scope requires a user_id.")

        if self.role not in ROLES:
            raise ScopeError(f"Unknown tenant role: {self.role!r}.")

        if self.actor.actor_type != ACTOR_USER:
            raise ScopeError("A tenant scope belongs to a user actor.")

        if self.actor.actor_id != self.user_id:
            raise ScopeError("The tenant scope actor must be the scoped user.")


@dataclass(frozen=True)
class SystemScope:
    """The deployment credential. It is never a user, role or membership."""

    actor: Actor

    def __post_init__(self) -> None:
        if self.actor.actor_type != ACTOR_SYSTEM:
            raise ScopeError("A system scope belongs to a system actor.")


DataScope = Union[TenantScope, SystemScope]


def require_tenant_scope(scope: DataScope | None) -> TenantScope:
    """Fail closed: a missing scope, or a system scope, is not a tenant."""
    if not isinstance(scope, TenantScope):
        raise ScopeError("This operation requires an explicit tenant scope.")

    return scope


def system_scope(label: str = "api-key") -> SystemScope:
    return SystemScope(actor=Actor(actor_type=ACTOR_SYSTEM, label=label))


__all__ = [
    "ACTOR_ANONYMOUS",
    "ACTOR_SYSTEM",
    "ACTOR_USER",
    "Actor",
    "DataScope",
    "ROLES",
    "ScopeError",
    "SystemScope",
    "TenantScope",
    "require_tenant_scope",
    "system_scope",
]
