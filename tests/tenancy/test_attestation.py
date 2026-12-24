"""Attestation is explicit, idempotent and never overwritten silently."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.storage.models import SecurityAuditEvent
from ai_eval_platform.tenancy.attestation import (
    AttestationConflict,
    AttestationError,
    AttestationService,
)
from ai_eval_platform.tenancy.service import TenancyService


def tenant_for(session, owner_user_id: str):
    tenant = TenancyService(session).create_tenant(
        slug="acme", name="ACME", owner_user_id=owner_user_id
    )
    session.commit()
    return tenant


def test_attestation_records_the_operator_and_evidence(session, users):
    tenant = tenant_for(session, users["owner"])
    service = AttestationService(session)

    attestation = service.attest(
        tenant_id=tenant.tenant_id,
        entity_type="agent",
        entity_id="agent-legacy-1",
        approved_by="Jane Doe",
        evidence_reference="ticket OPS-1234",
        note="listed in the 2025 inventory",
    )
    session.commit()

    assert attestation.tenant_id == tenant.tenant_id
    assert attestation.entity_type == "agent"
    assert service.summary() == {"agent": 1}
    assert service.tenant_summary(tenant.tenant_id) == {"agent": 1}

    audit = session.scalar(
        select(SecurityAuditEvent).where(
            SecurityAuditEvent.action == "ownership.attested"
        )
    )
    assert audit.target_id == "agent-legacy-1"
    assert audit.actor_label == "Jane Doe"


def test_identical_attestation_is_idempotent(session, users):
    tenant = tenant_for(session, users["owner"])
    service = AttestationService(session)
    values = dict(
        tenant_id=tenant.tenant_id,
        entity_type="agent",
        entity_id="agent-legacy-1",
        approved_by="Jane Doe",
        evidence_reference="ticket OPS-1234",
        note=None,
    )

    first = service.attest(**values)
    second = service.attest(**values)

    assert first.attestation_id == second.attestation_id
    assert service.summary() == {"agent": 1}


def test_a_different_attestation_is_refused(session, users):
    tenant = tenant_for(session, users["owner"])
    service = AttestationService(session)
    service.attest(
        tenant_id=tenant.tenant_id,
        entity_type="agent",
        entity_id="agent-legacy-1",
        approved_by="Jane Doe",
        evidence_reference="ticket OPS-1234",
    )

    with pytest.raises(AttestationConflict):
        service.attest(
            tenant_id=tenant.tenant_id,
            entity_type="agent",
            entity_id="agent-legacy-1",
            approved_by="John Roe",
            evidence_reference="a different ticket",
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"tenant_id": "tenant-missing"},
        {"entity_id": ""},
        {"entity_type": "  "},
        {"approved_by": ""},
        {"evidence_reference": ""},
    ],
)
def test_incomplete_attestations_are_refused(session, users, overrides):
    tenant = tenant_for(session, users["owner"])
    values = dict(
        tenant_id=tenant.tenant_id,
        entity_type="agent",
        entity_id="agent-legacy-1",
        approved_by="Jane Doe",
        evidence_reference="ticket OPS-1234",
    )
    values.update(overrides)

    with pytest.raises(AttestationError):
        AttestationService(session).attest(**values)
