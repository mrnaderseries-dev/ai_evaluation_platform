"""Tenant membership administration.

Every path carries a tenant id, and every one of them re-resolves the caller's
membership from the database before doing anything. A tenant the caller does
not belong to is reported as 404, which is the same answer as a tenant that
does not exist: knowing an id is not authority to learn that it is real.

Members are addressed by user id. Removing a member removes a membership row;
it never touches the user, their identities, or their memberships elsewhere.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response

from ai_eval_platform.api.auth_routes import AuthenticatedRequest, current_identity
from ai_eval_platform.api.models import (
    InvitationAccepted,
    InvitationCreated,
    InvitationRequest,
    MemberResponse,
    MembershipChanged,
    MembershipSummary,
    RoleChangeRequest,
)
from ai_eval_platform.storage.repositories import (
    OIDCIdentityRepository,
    TenantRepository,
    UserRepository,
)

router = APIRouter(prefix="/tenants", tags=["tenants"])


def _member_response(auth: AuthenticatedRequest, membership) -> MemberResponse:
    user = UserRepository(auth.db).get(membership.user_id)
    identity = OIDCIdentityRepository(auth.db).get_by_user(membership.user_id)

    return MemberResponse(
        membership_id=membership.membership_id,
        user_id=membership.user_id,
        display_name=user.display_name if user else None,
        email=identity.email if identity else None,
        role=membership.role,
        status=membership.status,
        created_at=membership.created_at,
    )


@router.get("", response_model=list[MembershipSummary])
def list_my_tenants(
    auth: AuthenticatedRequest = Depends(current_identity),
) -> list[MembershipSummary]:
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

    return summaries


@router.get("/{tenant_id}/members", response_model=list[MemberResponse])
def list_members(
    tenant_id: str,
    auth: AuthenticatedRequest = Depends(current_identity),
) -> list[MemberResponse]:
    scope = auth.service.resolve_scope(tenant_id, auth.user.user_id)
    memberships = auth.service.list_members(tenant_id, scope)

    return [_member_response(auth, membership) for membership in memberships]


@router.post(
    "/{tenant_id}/invitations",
    response_model=InvitationCreated,
    status_code=201,
)
def create_invitation(
    tenant_id: str,
    payload: InvitationRequest,
    auth: AuthenticatedRequest = Depends(current_identity),
) -> InvitationCreated:
    scope = auth.service.resolve_scope(tenant_id, auth.user.user_id)
    grant = auth.service.invite(
        tenant_id=tenant_id,
        scope=scope,
        email=payload.email,
        role=payload.role,
        ttl_seconds=auth.runtime.invitation_ttl_seconds,
    )

    return InvitationCreated(
        invitation_id=grant.invitation.invitation_id,
        tenant_id=grant.invitation.tenant_id,
        email=grant.invitation.email,
        role=grant.invitation.role,
        expires_at=grant.invitation.expires_at,
        token=grant.token,
    )


@router.post("/invitations/accept", response_model=InvitationAccepted)
def accept_invitation(
    token: str = Query(min_length=16, max_length=512),
    auth: AuthenticatedRequest = Depends(current_identity),
) -> InvitationAccepted:
    membership = auth.service.accept_invitation(
        token=token,
        user_id=auth.user.user_id,
    )

    return InvitationAccepted(
        tenant_id=membership.tenant_id,
        role=membership.role,
        membership_id=membership.membership_id,
    )


@router.patch("/{tenant_id}/members/{user_id}", response_model=MembershipChanged)
def change_member_role(
    tenant_id: str,
    user_id: str,
    payload: RoleChangeRequest,
    auth: AuthenticatedRequest = Depends(current_identity),
) -> MembershipChanged:
    scope = auth.service.resolve_scope(tenant_id, auth.user.user_id)
    membership = auth.service.change_role(
        tenant_id=tenant_id,
        scope=scope,
        target_user_id=user_id,
        new_role=payload.role,
    )

    return MembershipChanged(
        user_id=membership.user_id,
        role=membership.role,
        status=membership.status,
    )


@router.post(
    "/{tenant_id}/members/{user_id}/deactivate",
    response_model=MembershipChanged,
)
def deactivate_member(
    tenant_id: str,
    user_id: str,
    auth: AuthenticatedRequest = Depends(current_identity),
) -> MembershipChanged:
    scope = auth.service.resolve_scope(tenant_id, auth.user.user_id)
    membership = auth.service.deactivate_member(
        tenant_id=tenant_id,
        scope=scope,
        target_user_id=user_id,
    )

    return MembershipChanged(
        user_id=membership.user_id,
        role=membership.role,
        status=membership.status,
    )


@router.post(
    "/{tenant_id}/members/{user_id}/reactivate",
    response_model=MembershipChanged,
)
def reactivate_member(
    tenant_id: str,
    user_id: str,
    auth: AuthenticatedRequest = Depends(current_identity),
) -> MembershipChanged:
    scope = auth.service.resolve_scope(tenant_id, auth.user.user_id)
    membership = auth.service.reactivate_member(
        tenant_id=tenant_id,
        scope=scope,
        target_user_id=user_id,
    )

    return MembershipChanged(
        user_id=membership.user_id,
        role=membership.role,
        status=membership.status,
    )


@router.delete("/{tenant_id}/members/{user_id}", status_code=204)
def remove_member(
    tenant_id: str,
    user_id: str,
    auth: AuthenticatedRequest = Depends(current_identity),
) -> Response:
    scope = auth.service.resolve_scope(tenant_id, auth.user.user_id)
    auth.service.remove_member(
        tenant_id=tenant_id,
        scope=scope,
        target_user_id=user_id,
    )

    return Response(status_code=204)


__all__ = ["router"]
