"""Explicit operator attestation for records that predate tenancy.

There is no inference here. A legacy record becomes owned only when a named
operator states the owner and cites evidence; the statement is stored, audited
and never overwritten by a second, different one. A record with no attestation
stays unresolved, and unresolved means invisible to tenant-scoped paths rather
than assigned to a default tenant.

Attestation writes a statement. It does not move data, and Stage 1 deliberately
does not pretend to: ownership columns and their backfill are a later stage.
"""

from __future__ import annotations

from typing import Any

from ai_eval_platform.security.audit import OUTCOME_SUCCESS, SecurityAuditWriter
from ai_eval_platform.storage.models import OwnershipAttestation
from ai_eval_platform.storage.repositories import (
    OwnershipAttestationRepository,
    TenantRepository,
)
from ai_eval_platform.tenancy.context import Actor, ACTOR_SYSTEM

OWNERSHIP_ATTESTED = "ownership.attested"


class AttestationError(RuntimeError):
    """The attestation cannot be recorded as stated."""

    status_code = 400


class AttestationConflict(AttestationError):
    """A different attestation already exists for this entity."""

    status_code = 409


class AttestationService:
    def __init__(self, session: Any) -> None:
        self._session = session
        self._attestations = OwnershipAttestationRepository(session)
        self._tenants = TenantRepository(session)
        self._audit = SecurityAuditWriter(session)

    def attest(
        self,
        *,
        tenant_id: str,
        entity_type: str,
        entity_id: str,
        approved_by: str,
        evidence_reference: str,
        note: str | None = None,
    ) -> OwnershipAttestation:
        tenant = self._tenants.get(tenant_id)

        if tenant is None:
            raise AttestationError("The tenant does not exist.")

        if tenant.status != "active":
            raise AttestationError("The tenant is not active.")

        normalized_type = entity_type.strip().lower()
        normalized_entity = entity_id.strip()
        approver = approved_by.strip()
        evidence = evidence_reference.strip()

        if not normalized_type or not normalized_entity:
            raise AttestationError("An entity type and entity id are required.")

        if not approver:
            raise AttestationError("An approving operator is required.")

        if not evidence:
            raise AttestationError("An evidence reference is required.")

        existing = self._attestations.get(normalized_type, normalized_entity)

        if existing is not None:
            unchanged = (
                existing.tenant_id == tenant_id
                and existing.approved_by == approver
                and existing.evidence_reference == evidence
                and (existing.note or "") == (note or "")
            )

            if unchanged:
                return existing

            raise AttestationConflict(
                "A different attestation already exists for this entity."
            )

        attestation = self._attestations.add(
            OwnershipAttestation(
                tenant_id=tenant_id,
                entity_type=normalized_type,
                entity_id=normalized_entity,
                approved_by=approver,
                evidence_reference=evidence,
                note=note,
            )
        )
        self._audit.record(
            action=OWNERSHIP_ATTESTED,
            outcome=OUTCOME_SUCCESS,
            actor=Actor(actor_type=ACTOR_SYSTEM, label=approver),
            tenant_id=tenant_id,
            target_type=normalized_type,
            target_id=normalized_entity,
            detail={"evidence_reference": evidence},
        )
        return attestation

    def list_all(self) -> list[OwnershipAttestation]:
        return self._attestations.list_all()

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}

        for attestation in self._attestations.list_all():
            counts[attestation.entity_type] = counts.get(attestation.entity_type, 0) + 1

        return dict(sorted(counts.items()))

    def tenant_summary(self, tenant_id: str) -> dict[str, int]:
        counts: dict[str, int] = {}

        for attestation in self._attestations.list_all():
            if attestation.tenant_id != tenant_id:
                continue

            counts[attestation.entity_type] = counts.get(attestation.entity_type, 0) + 1

        return dict(sorted(counts.items()))


__all__ = [
    "AttestationConflict",
    "AttestationError",
    "AttestationService",
    "OWNERSHIP_ATTESTED",
]
