"""Membership lifecycle, role invariants and the audit trail."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.security.session import SessionError, SessionPolicy
from ai_eval_platform.storage.models import Membership, SecurityAuditEvent, User
from ai_eval_platform.storage.repositories import OIDCIdentityRepository
from ai_eval_platform.tenancy.service import (
    InvitationError,
    LastOwnerError,
    MembershipNotFoundError,
    TenancyDenied,
    TenancyError,
    TenancyService,
    TenantConflictError,
    TenantNotFoundError,
)


def create_tenant(session, owner_user_id: str, slug: str = "acme"):
    tenant = TenancyService(session).create_tenant(
        slug=slug,
        name=slug.title(),
        owner_user_id=owner_user_id,
    )
    session.commit()
    return tenant


def audit_rows(session, *, outcome: str | None = None):
    statement = select(SecurityAuditEvent)

    if outcome is not None:
        statement = statement.where(SecurityAuditEvent.outcome == outcome)

    return list(session.scalars(statement))


def test_create_tenant_creates_an_active_owner_and_an_audit_row(session, users):
    tenant = create_tenant(session, users["owner"])
    membership = session.scalar(
        select(Membership).where(Membership.tenant_id == tenant.tenant_id)
    )

    assert membership.role == "owner"
    assert membership.status == "active"
    assert membership.user_id == users["owner"]
    assert [row.action for row in audit_rows(session)] == ["tenant.created"]


def test_duplicate_slug_is_refused(session, users):
    create_tenant(session, users["owner"])

    with pytest.raises(TenantConflictError):
        TenancyService(session).create_tenant(
            slug="acme",
            name="Again",
            owner_user_id=users["admin"],
        )


def test_invalid_slug_is_refused(session, users):
    with pytest.raises(TenancyError):
        TenancyService(session).create_tenant(
            slug="Not A Slug!",
            name="Bad",
            owner_user_id=users["owner"],
        )


def test_scope_requires_a_real_membership(session, users):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)

    with pytest.raises(MembershipNotFoundError):
        service.resolve_scope(tenant.tenant_id, users["stranger"])

    with pytest.raises(TenantNotFoundError):
        service.resolve_scope("tenant-does-not-exist", users["owner"])


def test_invitation_is_single_use_and_binds_the_verified_email(session, users):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)
    scope = service.resolve_scope(tenant.tenant_id, users["owner"])

    grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=scope,
        email="editor@example.test",
        role="editor",
    )
    session.commit()

    membership = service.accept_invitation(
        token=grant.token, user_id=users["editor"]
    )
    session.commit()

    assert membership.role == "editor"
    assert membership.status == "active"

    with pytest.raises(InvitationError):
        service.accept_invitation(token=grant.token, user_id=users["editor"])


def test_invitation_cannot_be_accepted_by_another_address(session, users):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)
    scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=scope,
        email="viewer@example.test",
        role="viewer",
    )
    session.commit()

    with pytest.raises(InvitationError):
        service.accept_invitation(token=grant.token, user_id=users["admin"])


def test_invitation_requires_a_verified_email(session, users):
    from ai_eval_platform.storage.models import OIDCIdentity

    identity = session.scalar(
        select(OIDCIdentity).where(OIDCIdentity.user_id == users["stranger"])
    )
    identity.email_verified = False

    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)
    scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=scope,
        email="stranger@example.test",
        role="viewer",
    )
    session.commit()

    with pytest.raises(InvitationError):
        service.accept_invitation(token=grant.token, user_id=users["stranger"])


def test_admin_cannot_grant_owner_and_the_denial_is_audited(
    session, users, denied_writer
):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session, denied_writer=denied_writer)
    owner_scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    admin_grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        email="admin@example.test",
        role="admin",
    )
    viewer_grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        email="viewer@example.test",
        role="viewer",
    )
    service.accept_invitation(token=admin_grant.token, user_id=users["admin"])
    service.accept_invitation(token=viewer_grant.token, user_id=users["viewer"])
    session.commit()

    admin_scope = service.resolve_scope(tenant.tenant_id, users["admin"])

    with pytest.raises(TenancyDenied):
        service.change_role(
            tenant_id=tenant.tenant_id,
            scope=admin_scope,
            target_user_id=users["viewer"],
            new_role="owner",
        )

    denied = audit_rows(session, outcome="denied")
    assert [row.action for row in denied] == ["membership.role_change"]
    assert denied[0].detail["reason"] == "role_policy"


def test_admin_cannot_change_their_own_role(session, users, denied_writer):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session, denied_writer=denied_writer)
    owner_scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        email="admin@example.test",
        role="admin",
    )
    service.accept_invitation(token=grant.token, user_id=users["admin"])
    session.commit()

    admin_scope = service.resolve_scope(tenant.tenant_id, users["admin"])

    with pytest.raises(TenancyDenied):
        service.change_role(
            tenant_id=tenant.tenant_id,
            scope=admin_scope,
            target_user_id=users["admin"],
            new_role="editor",
        )


def test_a_sole_owner_cannot_demote_or_remove_themselves(session, users, denied_writer):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session, denied_writer=denied_writer)
    scope = service.resolve_scope(tenant.tenant_id, users["owner"])

    with pytest.raises(LastOwnerError):
        service.change_role(
            tenant_id=tenant.tenant_id,
            scope=scope,
            target_user_id=users["owner"],
            new_role="editor",
        )

    with pytest.raises(LastOwnerError):
        service.remove_member(
            tenant_id=tenant.tenant_id,
            scope=scope,
            target_user_id=users["owner"],
        )

    denials = audit_rows(session, outcome="denied")
    assert [row.detail["reason"] for row in denials] == ["last_owner", "last_owner"]


def test_an_owner_may_step_down_when_another_owner_remains(session, users):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)
    owner_scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        email="admin@example.test",
        role="owner",
    )
    service.accept_invitation(token=grant.token, user_id=users["admin"])
    session.commit()

    membership = service.change_role(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        target_user_id=users["owner"],
        new_role="viewer",
    )

    assert membership.role == "viewer"


def test_removing_a_member_keeps_the_user_and_other_tenants(session, users):
    tenant_a = create_tenant(session, users["owner"], slug="alpha")
    tenant_b = create_tenant(session, users["owner"], slug="beta")
    service = TenancyService(session)
    scope_a = service.resolve_scope(tenant_a.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant_a.tenant_id,
        scope=scope_a,
        email="editor@example.test",
        role="editor",
    )
    service.accept_invitation(token=grant.token, user_id=users["editor"])
    scope_b = service.resolve_scope(tenant_b.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant_b.tenant_id,
        scope=scope_b,
        email="editor@example.test",
        role="viewer",
    )
    service.accept_invitation(token=grant.token, user_id=users["editor"])
    session.commit()

    service.remove_member(
        tenant_id=tenant_a.tenant_id,
        scope=scope_a,
        target_user_id=users["editor"],
    )
    session.commit()

    assert session.get(User, users["editor"]) is not None
    assert service.resolve_scope(tenant_b.tenant_id, users["editor"]).role == "viewer"

    with pytest.raises(MembershipNotFoundError):
        service.resolve_scope(tenant_a.tenant_id, users["editor"])


def test_roles_are_per_tenant(session, users):
    tenant_a = create_tenant(session, users["owner"], slug="alpha")
    tenant_b = create_tenant(session, users["owner"], slug="beta")
    service = TenancyService(session)
    owner_scope = service.resolve_scope(tenant_a.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant_a.tenant_id,
        scope=owner_scope,
        email="viewer@example.test",
        role="viewer",
    )
    service.accept_invitation(token=grant.token, user_id=users["viewer"])
    grant_b = service.invite(
        tenant_id=tenant_b.tenant_id,
        scope=service.resolve_scope(tenant_b.tenant_id, users["owner"]),
        email="viewer@example.test",
        role="admin",
    )
    service.accept_invitation(token=grant_b.token, user_id=users["viewer"])
    session.commit()

    assert service.resolve_scope(tenant_a.tenant_id, users["viewer"]).role == "viewer"
    assert service.resolve_scope(tenant_b.tenant_id, users["viewer"]).role == "admin"


def test_deactivated_members_lose_their_scope(session, users):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)
    owner_scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    grant = service.invite(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        email="editor@example.test",
        role="editor",
    )
    service.accept_invitation(token=grant.token, user_id=users["editor"])
    session.commit()

    service.deactivate_member(
        tenant_id=tenant.tenant_id,
        scope=owner_scope,
        target_user_id=users["editor"],
    )
    session.commit()

    with pytest.raises(MembershipNotFoundError):
        service.resolve_scope(tenant.tenant_id, users["editor"])


def test_session_round_trip_and_revocation(session, users):
    tenant = create_tenant(session, users["owner"])
    service = TenancyService(session)
    scope = service.resolve_scope(tenant.tenant_id, users["owner"])
    user = session.get(User, scope.user_id)
    identity = OIDCIdentityRepository(session).get_by_user(user.user_id)
    token, auth_session = service.issue_session(
        user=user,
        identity=identity,
        policy=SessionPolicy(ttl_seconds=600, cookie_secure=False),
    )
    session.commit()

    resolved, resolved_user = service.resolve_session(token)
    assert resolved.session_id == auth_session.session_id
    assert resolved_user.user_id == user.user_id

    service.revoke_session(auth_session, user)
    session.commit()

    with pytest.raises(SessionError):
        service.resolve_session(token)
