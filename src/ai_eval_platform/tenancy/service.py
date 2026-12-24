"""Tenant and membership lifecycle.

Every mutation here follows the same shape: resolve the actor's membership from
the database, check the permission matrix, mutate, and write the audit row in
the same transaction. A denied request is audited on a separate transaction
after the request transaction is rolled back, because a row written inside a
rollback is not a record of anything.

The last-Owner rule cannot be a count followed by an update: two concurrent
requests would both see two owners and both succeed. The tenant row is locked
with ``SELECT ... FOR UPDATE`` before the count, which serialises every
ownership-sensitive change for that tenant. SQLite ignores the clause, so the
concurrency test for this rule runs only against PostgreSQL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta, timezone
from typing import Any

from ai_eval_platform.security.audit import (
    DeniedAttemptAuditWriter,
    OUTCOME_SUCCESS,
    SecurityAuditWriter,
)
from ai_eval_platform.security.authorization import (
    Permission,
    Role,
    assignable_roles,
    can_change_role,
    can_remove_member,
    has_permission,
    parse_role,
)
from ai_eval_platform.security.oidc import VerifiedIdentity
from ai_eval_platform.security.session import (
    SessionError,
    SessionPolicy,
    expires_at,
    hash_token,
    is_active,
    issue_token,
    utc_now,
)
from ai_eval_platform.storage.models import (
    Invitation,
    Membership,
    OIDCIdentity,
    Tenant,
    User,
    UserSession,
)
from ai_eval_platform.storage.repositories import (
    InvitationRepository,
    MembershipRepository,
    OIDCIdentityRepository,
    SessionRepository,
    TenantRepository,
    UserRepository,
)
from ai_eval_platform.tenancy.context import Actor, ACTOR_USER, TenantScope

TENANT_CREATED = "tenant.created"
MEMBER_INVITED = "membership.invited"
MEMBER_ROLE_CHANGED = "membership.role_changed"
MEMBER_DEACTIVATED = "membership.deactivated"
MEMBER_REACTIVATED = "membership.reactivated"
MEMBER_REMOVED = "membership.removed"
INVITATION_ACCEPTED = "invitation.accepted"
LOGIN_SUCCEEDED = "auth.login_succeeded"
LOGOUT = "auth.logout"

_SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")

DEFAULT_INVITATION_TTL_SECONDS = 7 * 24 * 60 * 60


class TenancyError(RuntimeError):
    """A membership or tenant operation cannot be completed."""

    status_code = 400


class TenantNotFoundError(TenancyError):
    status_code = 404


class MembershipNotFoundError(TenancyError):
    status_code = 404


class TenantConflictError(TenancyError):
    status_code = 409


class MembershipConflictError(TenancyError):
    status_code = 409


class LastOwnerError(TenancyError):
    status_code = 409


class InvitationError(TenancyError):
    status_code = 400


class TenancyDenied(TenancyError):
    """The authorization matrix refused the attempt; it has been audited."""

    status_code = 403


@dataclass(frozen=True)
class InvitationGrant:
    invitation: Invitation
    token: str


class TenancyService:
    def __init__(
        self,
        session: Any,
        *,
        denied_writer: DeniedAttemptAuditWriter | None = None,
    ) -> None:
        self._session = session
        self._tenants = TenantRepository(session)
        self._users = UserRepository(session)
        self._identities = OIDCIdentityRepository(session)
        self._memberships = MembershipRepository(session)
        self._invitations = InvitationRepository(session)
        self._sessions = SessionRepository(session)
        self._audit = SecurityAuditWriter(session)
        self._denied = denied_writer or DeniedAttemptAuditWriter()

    def _actor(self, user: User) -> Actor:
        return Actor(actor_type=ACTOR_USER, actor_id=user.user_id, label=user.display_name)

    def _deny(
        self,
        *,
        action: str,
        actor: Actor,
        tenant_id: str | None,
        target_type: str | None,
        target_id: str | None,
        detail: dict[str, Any],
        error: type[TenancyError] = TenancyDenied,
    ) -> None:
        self._session.rollback()
        self._denied.record(
            action=action,
            actor=actor,
            tenant_id=tenant_id,
            target_type=target_type,
            target_id=target_id,
            detail=detail,
        )

        if error is LastOwnerError:
            raise LastOwnerError("A tenant must keep at least one active owner.")

        raise TenancyDenied("The role does not permit this operation.")

    def create_tenant(
        self,
        *,
        slug: str,
        name: str,
        owner_user_id: str,
    ) -> Tenant:
        normalized = slug.strip().lower()

        if not _SLUG_PATTERN.match(normalized):
            raise TenancyError(
                "A tenant slug must be 2-64 lowercase letters, digits or hyphens."
            )

        if not name.strip():
            raise TenancyError("A tenant name is required.")

        owner = self._users.get(owner_user_id)

        if owner is None:
            raise TenantNotFoundError("The owner user does not exist.")

        if owner.status != "active":
            raise TenancyError("A suspended or disabled user cannot own a tenant.")

        if self._tenants.get_by_slug(normalized) is not None:
            raise TenantConflictError("That tenant slug is already in use.")

        tenant = self._tenants.add(
            Tenant(slug=normalized, name=name.strip(), status="active")
        )
        membership = self._memberships.add(
            Membership(
                tenant_id=tenant.tenant_id,
                user_id=owner.user_id,
                role=Role.OWNER.value,
                status="active",
            )
        )
        self._audit.record(
            action=TENANT_CREATED,
            outcome=OUTCOME_SUCCESS,
            actor=self._actor(owner),
            tenant_id=tenant.tenant_id,
            target_type="tenant",
            target_id=tenant.tenant_id,
            detail={
                "slug": tenant.slug,
                "owner_user_id": owner.user_id,
                "owner_membership_id": membership.membership_id,
            },
        )
        return tenant

    def resolve_scope(self, tenant_id: str, user_id: str) -> TenantScope:
        tenant = self._tenants.get(tenant_id)

        if tenant is None or tenant.status != "active":
            raise TenantNotFoundError("The tenant does not exist.")

        membership = self._memberships.get(tenant_id, user_id)

        if membership is None or membership.status != "active":
            raise MembershipNotFoundError("No active membership in this tenant.")

        user = self._users.get(user_id)

        if user is None or user.status != "active":
            raise MembershipNotFoundError("No active membership in this tenant.")

        return TenantScope(
            tenant_id=tenant_id,
            user_id=user_id,
            role=membership.role,
            actor=self._actor(user),
        )

    def list_members(self, tenant_id: str, scope: TenantScope) -> list[Membership]:
        self._check(scope, tenant_id, Permission.RESOURCE_READ, "membership.listed")
        return self._memberships.list_for_tenant(tenant_id)

    def invite(
        self,
        *,
        tenant_id: str,
        scope: TenantScope,
        email: str,
        role: str,
        ttl_seconds: int = DEFAULT_INVITATION_TTL_SECONDS,
    ) -> InvitationGrant:
        target_role = parse_role(role)

        if target_role is None:
            raise TenancyError("Unknown role for an invitation.")

        self._check(
            scope,
            tenant_id,
            Permission.MEMBER_INVITE,
            "membership.invite",
            target_type="email",
            target_id=email,
            detail={"role": target_role.value},
        )

        if not self._can_assign(scope, target_role):
            self._deny(
                action="membership.invite",
                actor=scope.actor,
                tenant_id=tenant_id,
                target_type="email",
                target_id=email,
                detail={"role": target_role.value, "reason": "role_not_assignable"},
            )

        normalized_email = email.strip().lower()

        if "@" not in normalized_email:
            raise TenancyError("A valid email address is required.")

        if ttl_seconds <= 0:
            raise TenancyError("An invitation lifetime must be positive.")

        tenant = self._tenants.get(tenant_id)

        if tenant is None or tenant.status != "active":
            raise TenantNotFoundError("The tenant does not exist.")

        token = issue_token()
        invitation = self._invitations.add(
            Invitation(
                tenant_id=tenant_id,
                email=normalized_email,
                role=target_role.value,
                token_hash=hash_token(token),
                invited_by_user_id=scope.user_id,
                expires_at=utc_now() + timedelta(seconds=ttl_seconds),
            )
        )
        self._audit.record(
            action=MEMBER_INVITED,
            outcome=OUTCOME_SUCCESS,
            actor=scope.actor,
            tenant_id=tenant_id,
            target_type="invitation",
            target_id=invitation.invitation_id,
            detail={"role": target_role.value, "email": normalized_email},
        )
        return InvitationGrant(invitation=invitation, token=token)

    def accept_invitation(
        self,
        *,
        token: str,
        user_id: str,
    ) -> Membership:
        invitation = self._invitations.get_by_token_hash(hash_token(token))

        if invitation is None:
            raise InvitationError("The invitation is not valid.")

        user = self._users.get(user_id)

        if user is None or user.status != "active":
            raise InvitationError("The invitation cannot be accepted by this user.")

        identity = self._identities.get_by_user(user_id)

        if identity is None or not identity.email_verified or not identity.email:
            raise InvitationError(
                "Accepting an invitation requires a verified email from the provider."
            )

        if identity.email.lower() != invitation.email.lower():
            raise InvitationError("The invitation was issued to a different address.")

        now = utc_now()

        if invitation.accepted_at is not None:
            raise InvitationError("The invitation has already been accepted.")

        expiry = invitation.expires_at

        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)

        if expiry <= now:
            raise InvitationError("The invitation has expired.")

        existing = self._memberships.get(invitation.tenant_id, user_id)
        role = parse_role(invitation.role)

        if role is None:
            raise InvitationError("The invitation names an unknown role.")

        if existing is not None and existing.status == "active":
            raise MembershipConflictError("The user is already a member of this tenant.")

        if existing is None:
            membership = self._memberships.add(
                Membership(
                    tenant_id=invitation.tenant_id,
                    user_id=user_id,
                    role=role.value,
                    status="active",
                )
            )
        else:
            existing.role = role.value
            existing.status = "active"
            membership = existing

        invitation.accepted_at = now
        invitation.accepted_by_user_id = user_id
        self._audit.record(
            action=INVITATION_ACCEPTED,
            outcome=OUTCOME_SUCCESS,
            actor=self._actor(user),
            tenant_id=invitation.tenant_id,
            target_type="membership",
            target_id=membership.membership_id,
            detail={"role": role.value, "invitation_id": invitation.invitation_id},
        )
        return membership

    def change_role(
        self,
        *,
        tenant_id: str,
        scope: TenantScope,
        target_user_id: str,
        new_role: str,
    ) -> Membership:
        self._check(
            scope,
            tenant_id,
            Permission.MEMBER_ROLE_CHANGE,
            "membership.role_change",
            target_type="user",
            target_id=target_user_id,
            detail={"role": new_role},
        )
        tenant = self._lock_tenant(tenant_id)

        if tenant is None:
            raise TenantNotFoundError("The tenant does not exist.")

        scoped = self.resolve_scope(tenant_id, scope.user_id)
        target_role = parse_role(new_role)

        if target_role is None:
            raise TenancyError("Unknown role.")

        membership = self._memberships.get(tenant_id, target_user_id)

        if membership is None:
            raise MembershipNotFoundError("The user is not a member of this tenant.")

        if not can_change_role(
            scoped.role,
            membership.role,
            target_role,
            is_self=scoped.user_id == target_user_id,
        ):
            self._deny(
                action="membership.role_change",
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={
                    "from": membership.role,
                    "to": target_role.value,
                    "reason": "role_policy",
                },
            )

        if (
            membership.role == Role.OWNER.value
            and target_role is not Role.OWNER
            and self._memberships.count_active_owners(
                tenant_id, exclude_user_id=target_user_id
            )
            == 0
        ):
            self._deny(
                action="membership.role_change",
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={
                    "from": membership.role,
                    "to": target_role.value,
                    "reason": "last_owner",
                },
                error=LastOwnerError,
            )

        previous = membership.role
        membership.role = target_role.value
        self._audit.record(
            action=MEMBER_ROLE_CHANGED,
            outcome=OUTCOME_SUCCESS,
            actor=scoped.actor,
            tenant_id=tenant_id,
            target_type="membership",
            target_id=membership.membership_id,
            detail={"from": previous, "to": target_role.value},
        )
        return membership

    def deactivate_member(
        self,
        *,
        tenant_id: str,
        scope: TenantScope,
        target_user_id: str,
    ) -> Membership:
        return self._set_status(
            tenant_id=tenant_id,
            scope=scope,
            target_user_id=target_user_id,
            new_status="suspended",
            permission=Permission.MEMBER_DEACTIVATE,
            action=MEMBER_DEACTIVATED,
        )

    def reactivate_member(
        self,
        *,
        tenant_id: str,
        scope: TenantScope,
        target_user_id: str,
    ) -> Membership:
        return self._set_status(
            tenant_id=tenant_id,
            scope=scope,
            target_user_id=target_user_id,
            new_status="active",
            permission=Permission.MEMBER_DEACTIVATE,
            action=MEMBER_REACTIVATED,
        )

    def remove_member(
        self,
        *,
        tenant_id: str,
        scope: TenantScope,
        target_user_id: str,
    ) -> None:
        self._check(
            scope,
            tenant_id,
            Permission.MEMBER_REMOVE,
            "membership.remove",
            target_type="user",
            target_id=target_user_id,
        )
        tenant = self._lock_tenant(tenant_id)

        if tenant is None:
            raise TenantNotFoundError("The tenant does not exist.")

        scoped = self.resolve_scope(tenant_id, scope.user_id)
        membership = self._memberships.get(tenant_id, target_user_id)

        if membership is None:
            raise MembershipNotFoundError("The user is not a member of this tenant.")

        if not can_remove_member(
            scoped.role,
            membership.role,
            is_self=scoped.user_id == target_user_id,
        ):
            self._deny(
                action="membership.remove",
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={"role": membership.role, "reason": "role_policy"},
            )

        if (
            membership.role == Role.OWNER.value
            and membership.status == "active"
            and self._memberships.count_active_owners(
                tenant_id, exclude_user_id=target_user_id
            )
            == 0
        ):
            self._deny(
                action="membership.remove",
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={"role": membership.role, "reason": "last_owner"},
                error=LastOwnerError,
            )

        removed_role = membership.role
        self._memberships.delete(membership)
        self._audit.record(
            action=MEMBER_REMOVED,
            outcome=OUTCOME_SUCCESS,
            actor=scoped.actor,
            tenant_id=tenant_id,
            target_type="user",
            target_id=target_user_id,
            detail={"role": removed_role},
        )

    def _set_status(
        self,
        *,
        tenant_id: str,
        scope: TenantScope,
        target_user_id: str,
        new_status: str,
        permission: Permission,
        action: str,
    ) -> Membership:
        self._check(
            scope,
            tenant_id,
            permission,
            action,
            target_type="user",
            target_id=target_user_id,
            detail={"status": new_status},
        )
        tenant = self._lock_tenant(tenant_id)

        if tenant is None:
            raise TenantNotFoundError("The tenant does not exist.")

        scoped = self.resolve_scope(tenant_id, scope.user_id)
        membership = self._memberships.get(tenant_id, target_user_id)

        if membership is None:
            raise MembershipNotFoundError("The user is not a member of this tenant.")

        if (
            scoped.user_id == target_user_id
            and membership.role != Role.OWNER.value
        ):
            self._deny(
                action=action,
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={"reason": "self"},
            )

        if membership.role == Role.OWNER.value and not has_permission(
            scoped.role, Permission.MEMBER_ROLE_CHANGE
        ):
            self._deny(
                action=action,
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={"reason": "owner_target"},
            )

        if (
            new_status != "active"
            and membership.role == Role.OWNER.value
            and self._memberships.count_active_owners(
                tenant_id, exclude_user_id=target_user_id
            )
            == 0
        ):
            self._deny(
                action=action,
                actor=scoped.actor,
                tenant_id=tenant_id,
                target_type="user",
                target_id=target_user_id,
                detail={"reason": "last_owner"},
                error=LastOwnerError,
            )

        previous = membership.status
        membership.status = new_status
        self._audit.record(
            action=action,
            outcome=OUTCOME_SUCCESS,
            actor=scoped.actor,
            tenant_id=tenant_id,
            target_type="membership",
            target_id=membership.membership_id,
            detail={"from": previous, "to": new_status, "role": membership.role},
        )
        return membership

    def _check(
        self,
        scope: TenantScope,
        tenant_id: str,
        permission: Permission,
        action: str,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if scope.tenant_id != tenant_id:
            self._deny(
                action=action,
                actor=scope.actor,
                tenant_id=tenant_id,
                target_type=target_type,
                target_id=target_id,
                detail={"reason": "scope_mismatch"},
            )

        if not has_permission(scope.role, permission):
            self._deny(
                action=action,
                actor=scope.actor,
                tenant_id=tenant_id,
                target_type=target_type,
                target_id=target_id,
                detail={"reason": "permission", "permission": permission.value},
            )

    def _lock_tenant(self, tenant_id: str) -> Tenant | None:
        return self._tenants.get_for_update(tenant_id)

    def _can_assign(self, scope: TenantScope, role: Role) -> bool:
        return role in assignable_roles(scope.role)

    def authenticate_identity(self, identity: VerifiedIdentity) -> tuple[User, OIDCIdentity]:
        """Map a verified external identity to a local user; never a membership."""
        existing = self._identities.get(identity.issuer, identity.subject)
        now = utc_now()

        if existing is None:
            user = self._users.add(
                User(display_name=identity.display_name, status="active")
            )
            stored = self._identities.add(
                OIDCIdentity(
                    user_id=user.user_id,
                    issuer=identity.issuer,
                    subject=identity.subject,
                    email=identity.email,
                    email_verified=identity.email_verified,
                    display_name=identity.display_name,
                    last_login_at=now,
                )
            )
            self._audit.record(
                action=LOGIN_SUCCEEDED,
                outcome=OUTCOME_SUCCESS,
                actor=self._actor(user),
                tenant_id=None,
                target_type="user",
                target_id=user.user_id,
                detail={"issuer": identity.issuer, "new_user": True},
            )
            return user, stored

        user = self._users.get(existing.user_id)

        if user is None:
            raise TenancyError("The identity points at a missing user.")

        if user.status != "active":
            raise TenancyError("The user is not active.")

        existing.email = identity.email
        existing.email_verified = identity.email_verified
        existing.display_name = identity.display_name
        existing.last_login_at = now
        user.last_seen_at = now
        self._audit.record(
            action=LOGIN_SUCCEEDED,
            outcome=OUTCOME_SUCCESS,
            actor=self._actor(user),
            tenant_id=None,
            target_type="user",
            target_id=user.user_id,
            detail={"issuer": identity.issuer, "new_user": False},
        )
        return user, existing

    def issue_session(
        self,
        *,
        user: User,
        identity: OIDCIdentity,
        policy: SessionPolicy,
    ) -> tuple[str, UserSession]:
        token = issue_token()
        now = utc_now()
        auth_session = self._sessions.add(
            UserSession(
                user_id=user.user_id,
                identity_id=identity.identity_id,
                token_hash=hash_token(token),
                issued_at=now,
                expires_at=expires_at(now, policy),
                last_seen_at=now,
            )
        )
        return token, auth_session

    def resolve_session(self, token: str) -> tuple[UserSession, User]:
        try:
            token_hash = hash_token(token)
        except SessionError as exc:
            raise SessionError("The session token is not valid.") from exc

        auth_session = self._sessions.get_by_token_hash(token_hash)

        if auth_session is None or not is_active(
            expires_at=auth_session.expires_at,
            revoked_at=auth_session.revoked_at,
        ):
            raise SessionError("The session is not active.")

        user = self._users.get(auth_session.user_id)

        if user is None or user.status != "active":
            raise SessionError("The session is not active.")

        return auth_session, user

    def revoke_session(self, auth_session: UserSession, user: User) -> None:
        self._sessions.revoke(auth_session, utc_now())
        self._audit.record(
            action=LOGOUT,
            outcome=OUTCOME_SUCCESS,
            actor=self._actor(user),
            tenant_id=None,
            target_type="session",
            target_id=auth_session.session_id,
            detail={},
        )

    def memberships_for_user(self, user_id: str) -> list[Membership]:
        return self._memberships.list_for_user(user_id)


__all__ = [
    "DEFAULT_INVITATION_TTL_SECONDS",
    "InvitationError",
    "InvitationGrant",
    "LastOwnerError",
    "MembershipConflictError",
    "MembershipNotFoundError",
    "TenancyDenied",
    "TenancyError",
    "TenancyService",
    "TenantConflictError",
    "TenantNotFoundError",
]
