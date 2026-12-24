from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.evaluation.manifest import EvaluatorManifest, content_hash
from ai_eval_platform.storage.models import (
    EvaluatorManifestRecord,
    JudgeValidationLabelSetRecord,
    JudgeValidationRegistryRecord,
    Tenant,
)
from ai_eval_platform.storage.validation_registry import (
    JudgeValidationRegistry,
    JudgeValidationRegistryError,
    _row_hash,
)
from ai_eval_platform.validation.derivation import JudgeValidationRequest, ReasonCode
from ai_eval_platform.validation.external import build_external_label_set, external_source_from_payload
from ai_eval_platform.validation.item_set import (
    AnswerOrigin,
    ItemClaim,
    SourceDocument,
    ValidationItem,
    build_item_set,
    build_risk_assignment,
)
from ai_eval_platform.validation.judge_outcomes import JudgeOutcome
from ai_eval_platform.validation.labels import ClaimAnnotation, ResolutionMethod, build_label_set
from ai_eval_platform.validation.strata import JudgeReceipt

UTC = timezone.utc
REGISTERED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SEEN = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
VALID_FROM = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
VALID_UNTIL = VALID_FROM + timedelta(days=90)
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
CREATED = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
TENANT = "tenant-a"
METRIC = "invented_metric"
OUTPUTS = "e" * 64


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _item(index: int, origin=AnswerOrigin.REAL_AGENT_OUTPUT, salt="") -> ValidationItem:
    body = f"Invented document {salt}{index}. The lamp is blue."
    return ValidationItem(
        item_id=f"item-{index:03d}",
        question=f"What colour is lamp {index}?",
        source_document=SourceDocument(document_id=f"doc-{index}", content_hash=_sha(body), text=body),
        answer=f"Lamp {index} is blue.",
        answer_origin=origin,
        claims=(ItemClaim(claim_id="c1", text=f"Lamp {index} is blue."),),
    )


def _annotation(item_id: str, label: str) -> ClaimAnnotation:
    return ClaimAnnotation(
        item_id=item_id,
        claim_id="c1",
        annotator_labels={"ann-a": label, "ann-b": label},
        final_label=label,
        resolution_method=ResolutionMethod.NOT_NEEDED,
        resolution_ref=None,
    )


def scenario(bad=22, good=22, level="LOW", salt=""):
    items, labels, receipts = [], [], []
    for index in range(1, bad + good + 1):
        is_bad = index <= bad
        items.append(_item(index, salt=salt))
        labels.append(_annotation(f"item-{index:03d}", "contradicted" if is_bad else "supported"))
        receipts.append(JudgeReceipt(f"item-{index:03d}", JudgeOutcome.REJECT if is_bad else JudgeOutcome.ACCEPT, 0))
    item_set = build_item_set(items)
    label_set = build_label_set(
        item_set, labels, annotators=("ann-a", "ann-b"), label_origin="human", annotation_isolation_attested=True
    )
    risk = build_risk_assignment(item_set, {entry.item_id: level for entry in item_set.items})
    return item_set, label_set, risk, tuple(receipts)


def _manifest(session) -> str:
    payload = EvaluatorManifest(
        metric_name=METRIC, implementation_version="invented/1", engine_kind="llm_judge", output_schema_version="out/1"
    ).canonical_payload()
    manifest_hash = content_hash(payload)
    if session.get(EvaluatorManifestRecord, manifest_hash) is None:
        session.add(
            EvaluatorManifestRecord(
                manifest_hash=manifest_hash, metric_name=METRIC, implementation_version="invented/1", payload=payload
            )
        )
    return manifest_hash


@pytest.fixture()
def registry(session):
    for tenant in ("tenant-a", "tenant-b"):
        session.add(Tenant(tenant_id=tenant, name=tenant, slug=tenant))
    session.flush()
    return JudgeValidationRegistry(session)


def register(registry, *, kind="CONFIRMATORY", binding=("PINNED_PROVIDER_REVISION", "provider-model@2026-11-30"), tenant=TENANT, bad=22, good=22, level="LOW", salt="", registered_at=REGISTERED):
    item_set, label_set, risk, receipts = scenario(bad, good, level, salt)
    manifest_hash = _manifest(registry.session)
    registry.add_item_set(item_set, tenant_id=tenant, created_at=registered_at)
    study = registry.register_study(
        tenant_id=tenant,
        study_kind=kind,
        manifest_hash=manifest_hash,
        metric_name=METRIC,
        item_set=item_set,
        risk_assignment=risk,
        model_binding_kind=binding[0],
        model_binding_reference=binding[1],
        tuning_content_hashes=["0" * 64],
        provenance_attestation="The tuning list is complete to the operator's knowledge.",
        registered_by="operator-1",
        registered_at=registered_at,
    )
    return study, label_set, receipts, manifest_hash


def record(registry, study, label_set, receipts, *, tenant=TENANT, record_type=None, level="LOW", seen=SEEN, unresolved=0, outputs=OUTPUTS, reason=None):
    registry.record_exposure(
        study_id=study.study_id, tenant_id=tenant, judge_outputs_content_hash=outputs, unresolved_error_count=unresolved, seen_at=seen
    )
    label_row = registry.add_label_set(label_set, tenant_id=tenant, created_at=CREATED)
    return registry.append_record(
        study_id=study.study_id,
        tenant_id=tenant,
        record_type=record_type or ("PILOT" if study.study_kind == "PILOT" else "VALIDATION"),
        risk_level=level,
        label_set_id=label_row.label_set_id,
        receipts=receipts,
        resolved_judge_error_count=0,
        valid_from=VALID_FROM,
        valid_until=VALID_UNTIL,
        recorded_by="operator-1",
        created_at=CREATED,
        reason=reason,
    )


def request(manifest_hash, tenant=TENANT, level="LOW"):
    return JudgeValidationRequest(manifest_hash=manifest_hash, metric_name=METRIC, risk_level=level, tenant_id=tenant)


def test_a_complete_confirmatory_study_produces_a_validated_tip_that_resolves(registry):
    study, labels, receipts, manifest_hash = register(registry)
    view = record(registry, study, labels, receipts)

    assert view.status == "VALIDATED" and view.record_type == "VALIDATION"
    tip = registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id=TENANT)
    assert tip == view and tip.is_current_tip is True
    decision = registry.resolve(request(manifest_hash), now=NOW)
    assert decision.validated is True and decision.reason_code is ReasonCode.VALIDATED
    assert (decision.record_id, decision.record_content_hash) == (view.record_id, view.content_hash)


def test_a_human_label_set_is_required_and_an_external_label_set_is_refused(registry):
    study, labels, receipts, manifest_hash = register(registry)
    source = external_source_from_payload(
        {
            "schema_version": "external-label-source/1",
            "name": "invented-benchmark",
            "source_reference": "invented reference",
            "licence": "invented licence",
            "file_hashes": {"labels.jsonl": "1" * 64},
            "labelling_statement": "invented statement",
            "annotation_rules_verifiable": False,
        }
    )
    external = build_external_label_set(
        source, labels.item_set, {(a.item_id, a.claim_id): a.final_label for a in labels.annotations}
    )

    with pytest.raises(JudgeValidationRegistryError):
        registry.add_label_set(external, tenant_id=TENANT, created_at=CREATED)
    assert registry.session.query(JudgeValidationLabelSetRecord).count() == 0
    with pytest.raises(JudgeValidationRegistryError):
        registry.append_record(
            study_id=study.study_id, tenant_id=TENANT, record_type="VALIDATION", risk_level="LOW",
            label_set_id=external.content_hash, receipts=receipts, resolved_judge_error_count=0,
            valid_from=VALID_FROM, valid_until=VALID_UNTIL, recorded_by="operator-1", created_at=CREATED,
        )
    assert registry.resolve(request(manifest_hash), now=NOW).reason_code is ReasonCode.RECORD_MISSING


def test_the_database_refuses_a_label_set_that_is_not_human(registry):
    study, labels, receipts, _ = register(registry)
    row = registry.add_label_set(labels, tenant_id=TENANT, created_at=CREATED)
    columns = {column.name: getattr(row, column.name) for column in JudgeValidationLabelSetRecord.__table__.columns}
    columns.update(label_set_id="forged", label_origin="external")

    with pytest.raises(IntegrityError):
        with registry.session.begin_nested():
            registry.session.add(JudgeValidationLabelSetRecord(**columns))
            registry.session.flush()


def test_a_mutable_model_alias_is_recorded_inconclusive_and_resolves_model_binding_unpinned(registry):
    study, labels, receipts, manifest_hash = register(registry, binding=("MUTABLE_ALIAS", "provider-model-latest"))
    view = record(registry, study, labels, receipts)

    assert view.status == "INCONCLUSIVE" and view.valid_until is None
    row = registry.session.get(JudgeValidationRegistryRecord, view.record_id)
    assert row.evidence_payload["eligibility_findings"] == ["MODEL_BINDING_UNPINNED"]
    assert registry.resolve(request(manifest_hash), now=NOW).reason_code is ReasonCode.MODEL_BINDING_UNPINNED


def test_a_pilot_is_never_validated(registry):
    study, labels, receipts, manifest_hash = register(registry, kind="PILOT")
    view = record(registry, study, labels, receipts)

    assert view.status == "PILOT_INCONCLUSIVE"
    assert registry.resolve(request(manifest_hash), now=NOW).reason_code is ReasonCode.PILOT_INCONCLUSIVE


def test_a_breach_is_rejected(registry):
    study, labels, receipts, manifest_hash = register(registry)
    accepted_bad = tuple(JudgeReceipt(r.item_id, JudgeOutcome.ACCEPT, 0) if i < 10 else r for i, r in enumerate(receipts))
    view = record(registry, study, labels, accepted_bad)

    assert view.status == "REJECTED"
    assert registry.resolve(request(manifest_hash), now=NOW).reason_code is ReasonCode.RECORD_REJECTED


def test_cross_tenant_and_cross_risk_lookups_return_nothing(registry):
    study, labels, receipts, manifest_hash = register(registry)
    record(registry, study, labels, receipts)

    assert registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id="tenant-b") is None
    assert registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", unowned=True) is None
    assert registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="HIGH", tenant_id=TENANT) is None
    assert registry.current_tip(manifest_hash=manifest_hash, metric_name="other_metric", risk_level="LOW", tenant_id=TENANT) is None
    for scoped in (request(manifest_hash, tenant="tenant-b"), request(manifest_hash, tenant=None), request(manifest_hash, level="HIGH")):
        decision = registry.resolve(scoped, now=NOW)
        assert decision.validated is False and decision.reason_code is ReasonCode.RECORD_MISSING
    with pytest.raises(ValueError):
        registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW")


def test_a_study_from_another_tenant_cannot_be_used(registry):
    study, labels, receipts, _ = register(registry)

    with pytest.raises(JudgeValidationRegistryError):
        record(registry, study, labels, receipts, tenant="tenant-b")


TAMPERING = [
    "UPDATE judge_validation_records SET status = 'REJECTED', valid_until = NULL",
    "UPDATE judge_validation_records SET valid_until = '2027-12-01 00:00:00'",
    "UPDATE judge_validation_records SET evidence_payload = '{}'",
    "UPDATE judge_validation_records SET model_binding_reference = 'other-model'",
    "UPDATE judge_validation_label_sets SET annotator_count = 3",
    "UPDATE judge_validation_item_sets SET item_count = 99",
    "UPDATE judge_validation_studies SET model_binding_kind = 'IMMUTABLE_MODEL_ID'",
    "UPDATE judge_validation_item_set_exposures SET seen_at = '2026-11-01 00:00:00'",
]


@pytest.mark.parametrize("statement", TAMPERING)
def test_tampered_rows_are_refused_and_never_resolve_validated(registry, statement):
    study, labels, receipts, manifest_hash = register(registry)
    record(registry, study, labels, receipts)
    registry.session.flush()
    registry.session.execute(text(statement))
    registry.session.expire_all()

    decision = registry.resolve(request(manifest_hash), now=NOW)
    assert decision.validated is False
    if statement.startswith("UPDATE judge_validation_records"):
        with pytest.raises(JudgeValidationRegistryError):
            registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id=TENANT)
        assert decision.reason_code is ReasonCode.RECORD_CONTENT_HASH_MISMATCH


def test_a_forged_status_with_a_recomputed_row_hash_is_still_refused(registry):
    study, labels, receipts, manifest_hash = register(registry)
    accepted_bad = tuple(JudgeReceipt(r.item_id, JudgeOutcome.ACCEPT, 0) if i < 10 else r for i, r in enumerate(receipts))
    view = record(registry, study, labels, accepted_bad)
    assert view.status == "REJECTED"
    row = registry.session.get(JudgeValidationRegistryRecord, view.record_id)
    row.status = "VALIDATED"
    row.valid_until = VALID_UNTIL
    row.row_hash = _row_hash(row)
    registry.session.flush()

    with pytest.raises(JudgeValidationRegistryError):
        registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id=TENANT)
    assert registry.resolve(request(manifest_hash), now=NOW).validated is False


def test_corrections_and_revocations_are_new_rows_and_the_chain_stays_linear(registry):
    study, labels, receipts, manifest_hash = register(registry)
    first = record(registry, study, labels, receipts)
    correction = record(registry, study, labels, receipts, record_type="CORRECTION", reason="relabelled one claim", outputs="f" * 64)

    assert correction.prior_record_id == first.record_id and correction.status == "VALIDATED"
    old = registry.session.get(JudgeValidationRegistryRecord, first.record_id)
    assert old.status == "VALIDATED" and old.content_hash == first.content_hash
    revocation = registry.revoke(record_id=correction.record_id, tenant_id=TENANT, reason="judge withdrawn", recorded_by="operator-1", created_at=CREATED)

    assert revocation.status == "REVOKED" and revocation.prior_record_id == correction.record_id
    assert registry.resolve(request(manifest_hash), now=NOW).reason_code is ReasonCode.RECORD_REVOKED
    assert registry.session.query(JudgeValidationRegistryRecord).count() == 3
    with pytest.raises(JudgeValidationRegistryError):
        registry.revoke(record_id=first.record_id, tenant_id=TENANT, reason="again", recorded_by="operator-1", created_at=CREATED)
    with pytest.raises(JudgeValidationRegistryError):
        record(registry, study, labels, receipts, record_type="CORRECTION", reason="after revocation", outputs="a" * 64)


def test_a_pilot_cannot_supersede_confirmatory_evidence(registry):
    study, labels, receipts, manifest_hash = register(registry)
    record(registry, study, labels, receipts)
    pilot, pilot_labels, pilot_receipts, _ = register(registry, kind="PILOT", salt="p", registered_at=REGISTERED + timedelta(hours=1))

    with pytest.raises(JudgeValidationRegistryError):
        record(registry, pilot, pilot_labels, pilot_receipts, seen=SEEN + timedelta(hours=1))


def test_an_exact_replay_returns_the_existing_record(registry):
    study, labels, receipts, _ = register(registry)
    first = record(registry, study, labels, receipts)
    again = record(registry, study, labels, receipts)

    assert again == first
    assert registry.session.query(JudgeValidationRegistryRecord).count() == 1


def test_the_database_refuses_a_second_root_for_one_identity(registry):
    study, labels, receipts, _ = register(registry)
    view = record(registry, study, labels, receipts)
    row = registry.session.get(JudgeValidationRegistryRecord, view.record_id)
    columns = {column.name: getattr(row, column.name) for column in JudgeValidationRegistryRecord.__table__.columns}
    columns.update(validation_record_id="forged-root")

    with pytest.raises(IntegrityError):
        with registry.session.begin_nested():
            registry.session.add(JudgeValidationRegistryRecord(**columns))
            registry.session.flush()


def test_unresolved_judge_errors_block_record_creation(registry):
    study, labels, receipts, _ = register(registry)

    with pytest.raises(JudgeValidationRegistryError):
        record(registry, study, labels, receipts, unresolved=1)
    assert registry.session.query(JudgeValidationRegistryRecord).count() == 0


def test_prior_results_from_another_study_prevent_validation(registry):
    first, labels, receipts, manifest_hash = register(registry, kind="PILOT")
    registry.record_exposure(study_id=first.study_id, tenant_id=TENANT, judge_outputs_content_hash=OUTPUTS, unresolved_error_count=0, seen_at=SEEN)
    second, *_ = register(registry, registered_at=REGISTERED + timedelta(days=1, hours=1))

    view = record(registry, second, labels, receipts, seen=SEEN + timedelta(days=1), outputs="d" * 64)

    assert second.attempt_ordinal == 2 and view.earlier_attempt_count == 1
    assert view.status == "INCONCLUSIVE" and view.item_set_had_prior_results is True
    assert registry.resolve(request(manifest_hash), now=NOW).validated is False


def test_writes_need_an_explicit_existing_tenant_and_aware_times(registry):
    item_set, *_ = scenario()

    for tenant in (None, "", "tenant-missing"):
        with pytest.raises(JudgeValidationRegistryError):
            registry.add_item_set(item_set, tenant_id=tenant, created_at=CREATED)
    with pytest.raises(JudgeValidationRegistryError):
        registry.add_item_set(item_set, tenant_id=TENANT, created_at=CREATED.replace(tzinfo=None))


def test_a_study_needs_a_persisted_manifest_with_the_same_metric(registry):
    item_set, _, risk, _ = scenario()
    registry.add_item_set(item_set, tenant_id=TENANT, created_at=CREATED)
    arguments = dict(
        tenant_id=TENANT, study_kind="CONFIRMATORY", item_set=item_set, risk_assignment=risk,
        model_binding_kind="PINNED_PROVIDER_REVISION", model_binding_reference="m@1", tuning_content_hashes=[],
        provenance_attestation="complete", registered_by="operator-1", registered_at=REGISTERED,
    )

    with pytest.raises(JudgeValidationRegistryError):
        registry.register_study(manifest_hash="9" * 64, metric_name=METRIC, **arguments)
    manifest_hash = _manifest(registry.session)
    with pytest.raises(JudgeValidationRegistryError):
        registry.register_study(manifest_hash=manifest_hash, metric_name="other_metric", **arguments)


def test_the_registry_has_no_update_or_delete_method():
    public = {name for name in dir(JudgeValidationRegistry) if not name.startswith("_")}

    assert public == {
        "add_item_set", "add_label_set", "append_record", "current_tip", "record_exposure", "register_study", "resolve",
        "revoke", "study_inputs",
    }


def test_a_forged_identity_column_with_a_recomputed_row_hash_is_refused(registry):
    study, labels, receipts, manifest_hash = register(registry)
    view = record(registry, study, labels, receipts)
    row = registry.session.get(JudgeValidationRegistryRecord, view.record_id)
    row.model_binding_reference = "another-pinned-model@2026-12-01"
    row.row_hash = _row_hash(row)
    registry.session.flush()

    with pytest.raises(JudgeValidationRegistryError):
        registry.current_tip(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id=TENANT)
    assert registry.resolve(request(manifest_hash), now=NOW).reason_code is ReasonCode.RECORD_CONTENT_HASH_MISMATCH


def test_a_record_needs_a_recorded_results_exposure(registry):
    study, labels, receipts, _ = register(registry)
    label_row = registry.add_label_set(labels, tenant_id=TENANT, created_at=CREATED)

    with pytest.raises(JudgeValidationRegistryError):
        registry.append_record(
            study_id=study.study_id, tenant_id=TENANT, record_type="VALIDATION", risk_level="LOW",
            label_set_id=label_row.label_set_id, receipts=receipts, resolved_judge_error_count=0,
            valid_from=VALID_FROM, valid_until=VALID_UNTIL, recorded_by="operator-1", created_at=CREATED,
        )
    assert registry.session.query(JudgeValidationRegistryRecord).count() == 0
