"""One permission matrix, checked in one place.

Handlers ask for a permission, never for a role name. That keeps the rules
testable as data and stops an ``if role == "admin"`` check from drifting away
from the documented policy.

Two invariants are enforced here rather than in the routes:

* an Admin may never grant Owner, promote themselves, or act on an Owner;
* only an Owner may change tenant settings or another Owner's membership.

The remaining invariant, that a tenant always keeps one active Owner, needs a
row lock and therefore lives in :mod:`ai_eval_platform.tenancy.service`.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum


class Role(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    EDITOR = "editor"
    VIEWER = "viewer"


class Permission(str, Enum):
    RESOURCE_READ = "resource.read"
    RESOURCE_WRITE = "resource.write"
    RESOURCE_DELETE = "resource.delete"
    EVALUATION_TRIGGER = "evaluation.trigger"
    MEMBER_INVITE = "member.invite"
    MEMBER_ROLE_CHANGE = "member.role.change"
    MEMBER_DEACTIVATE = "member.deactivate"
    MEMBER_REMOVE = "member.remove"
    TENANT_SETTINGS_UPDATE = "tenant.settings.update"


_READ_ONLY: frozenset[Permission] = frozenset({Permission.RESOURCE_READ})

_EDITOR: frozenset[Permission] = _READ_ONLY | {
    Permission.RESOURCE_WRITE,
    Permission.RESOURCE_DELETE,
    Permission.EVALUATION_TRIGGER,
}

_ADMIN: frozenset[Permission] = _EDITOR | {
    Permission.MEMBER_INVITE,
    Permission.MEMBER_ROLE_CHANGE,
    Permission.MEMBER_DEACTIVATE,
    Permission.MEMBER_REMOVE,
}

_OWNER: frozenset[Permission] = _ADMIN | {Permission.TENANT_SETTINGS_UPDATE}

ROLE_PERMISSIONS: Mapping[Role, frozenset[Permission]] = {
    Role.OWNER: frozenset(_OWNER),
    Role.ADMIN: frozenset(_ADMIN),
    Role.EDITOR: frozenset(_EDITOR),
    Role.VIEWER: frozenset(_READ_ONLY),
}

_ASSIGNABLE_ROLES: Mapping[Role, frozenset[Role]] = {
    Role.OWNER: frozenset(Role),
    Role.ADMIN: frozenset({Role.ADMIN, Role.EDITOR, Role.VIEWER}),
    Role.EDITOR: frozenset(),
    Role.VIEWER: frozenset(),
}


class PermissionDeniedError(PermissionError):
    """The actor holds a role that does not carry the permission."""

    def __init__(self, permission: Permission, role: str | None) -> None:
        self.permission = permission
        self.role = role
        super().__init__(
            f"Role {role!r} does not carry {permission.value!r}."
        )


class RoleChangeDeniedError(PermissionError):
    """The requested membership change violates the role policy."""


def parse_role(value: str | None) -> Role | None:
    if value is None:
        return None

    try:
        return Role(value)
    except ValueError:
        return None


def permissions_for(role: str | Role | None) -> frozenset[Permission]:
    resolved = role if isinstance(role, Role) else parse_role(role)

    if resolved is None:
        return frozenset()

    return ROLE_PERMISSIONS[resolved]


def has_permission(role: str | Role | None, permission: Permission) -> bool:
    return permission in permissions_for(role)


def require_permission(role: str | Role | None, permission: Permission) -> None:
    if not has_permission(role, permission):
        raise PermissionDeniedError(permission, role.value if isinstance(role, Role) else role)


def assignable_roles(actor_role: str | Role | None) -> frozenset[Role]:
    resolved = actor_role if isinstance(actor_role, Role) else parse_role(actor_role)

    if resolved is None:
        return frozenset()

    return _ASSIGNABLE_ROLES[resolved]


def can_change_role(
    actor_role: str | Role | None,
    current_role: str | Role | None,
    new_role: str | Role | None,
    *,
    is_self: bool,
) -> bool:
    """Whether ``actor_role`` may move a member from one role to another."""
    actor = actor_role if isinstance(actor_role, Role) else parse_role(actor_role)
    current = current_role if isinstance(current_role, Role) else parse_role(current_role)
    target = new_role if isinstance(new_role, Role) else parse_role(new_role)

    if actor is None or current is None or target is None:
        return False

    if is_self and actor is not Role.OWNER:
        return False

    if current is Role.OWNER and actor is not Role.OWNER:
        return False

    return target in assignable_roles(actor)


def can_remove_member(
    actor_role: str | Role | None,
    target_role: str | Role | None,
    *,
    is_self: bool,
) -> bool:
    actor = actor_role if isinstance(actor_role, Role) else parse_role(actor_role)
    target = target_role if isinstance(target_role, Role) else parse_role(target_role)

    if actor is None or target is None:
        return False

    if actor is Role.OWNER:
        return True

    if is_self:
        return False

    if actor is Role.ADMIN:
        return target is not Role.OWNER

    return False


__all__ = [
    "Permission",
    "PermissionDeniedError",
    "ROLE_PERMISSIONS",
    "Role",
    "RoleChangeDeniedError",
    "assignable_roles",
    "can_change_role",
    "can_remove_member",
    "has_permission",
    "parse_role",
    "permissions_for",
    "require_permission",
]
