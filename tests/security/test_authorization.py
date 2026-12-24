"""The permission matrix is data, and the two role invariants are enforced."""

from __future__ import annotations

import pytest

from ai_eval_platform.security.authorization import (
    Permission,
    PermissionDeniedError,
    Role,
    assignable_roles,
    can_change_role,
    can_remove_member,
    has_permission,
    parse_role,
    permissions_for,
    require_permission,
)


@pytest.mark.parametrize(
    ("role", "permission", "allowed"),
    [
        (Role.OWNER, Permission.RESOURCE_READ, True),
        (Role.VIEWER, Permission.RESOURCE_READ, True),
        (Role.VIEWER, Permission.RESOURCE_WRITE, False),
        (Role.VIEWER, Permission.EVALUATION_TRIGGER, False),
        (Role.EDITOR, Permission.RESOURCE_WRITE, True),
        (Role.EDITOR, Permission.MEMBER_INVITE, False),
        (Role.ADMIN, Permission.MEMBER_INVITE, True),
        (Role.ADMIN, Permission.TENANT_SETTINGS_UPDATE, False),
        (Role.OWNER, Permission.TENANT_SETTINGS_UPDATE, True),
    ],
)
def test_matrix(role, permission, allowed):
    assert has_permission(role, permission) is allowed


def test_unknown_and_missing_roles_carry_no_permission():
    assert permissions_for("superuser") == frozenset()
    assert permissions_for(None) == frozenset()
    assert parse_role("superuser") is None


def test_require_permission_names_the_permission():
    with pytest.raises(PermissionDeniedError) as excinfo:
        require_permission("viewer", Permission.RESOURCE_WRITE)

    assert excinfo.value.permission is Permission.RESOURCE_WRITE
    assert "resource.write" in str(excinfo.value)


def test_admin_can_assign_member_roles_but_not_owner():
    assert assignable_roles(Role.ADMIN) == {Role.ADMIN, Role.EDITOR, Role.VIEWER}
    assert Role.OWNER not in assignable_roles(Role.ADMIN)
    assert Role.OWNER in assignable_roles(Role.OWNER)


def test_admin_cannot_promote_self_or_anyone_to_owner():
    assert can_change_role(Role.ADMIN, Role.EDITOR, Role.OWNER, is_self=False) is False
    assert can_change_role(Role.ADMIN, Role.ADMIN, Role.OWNER, is_self=True) is False
    assert can_change_role(Role.ADMIN, Role.EDITOR, Role.ADMIN, is_self=False) is True


def test_only_an_owner_may_change_their_own_role():
    assert can_change_role(Role.OWNER, Role.OWNER, Role.ADMIN, is_self=True) is True
    assert can_change_role(Role.ADMIN, Role.ADMIN, Role.EDITOR, is_self=True) is False
    assert can_change_role(Role.EDITOR, Role.EDITOR, Role.VIEWER, is_self=True) is False


def test_admin_cannot_act_on_an_owner():
    assert can_change_role(Role.ADMIN, Role.OWNER, Role.ADMIN, is_self=False) is False
    assert can_remove_member(Role.ADMIN, Role.OWNER, is_self=False) is False
    assert can_remove_member(Role.OWNER, Role.OWNER, is_self=False) is True


def test_self_removal_is_owner_only():
    assert can_remove_member(Role.OWNER, Role.OWNER, is_self=True) is True
    assert can_remove_member(Role.ADMIN, Role.ADMIN, is_self=True) is False


def test_editor_and_viewer_manage_nobody():
    assert can_change_role(Role.EDITOR, Role.VIEWER, Role.EDITOR, is_self=False) is False
    assert can_remove_member(Role.VIEWER, Role.EDITOR, is_self=False) is False


def test_unknown_roles_are_never_allowed():
    assert can_change_role("admin", "editor", "superuser", is_self=False) is False
    assert can_remove_member("root", "viewer", is_self=False) is False
