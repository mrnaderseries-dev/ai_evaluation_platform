from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.cases.classification import Risk
from ai_eval_platform.cases.outcomes import (
    CASE_OUTCOME_VERSION,
    CaseOutcome,
    CaseOutcomeResult,
    CaseOutcomeRule,
    CaseReasonCode,
    Judgment,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    PersistedCaseOutcome,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationRun,
    PersistedEvaluationPlan,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    Tenant,
)
from ai_eval_platform.storage.repositories import (
    CaseOutcomeIntegrityError,
    CaseOutcomeRepository,
)
from ai_eval_platform.validation.derivation import JudgeValidationDecision, ReasonCode

COMPUTED = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
RESOLVED = datetime(2026, 12, 24, 8, 59, tzinfo=timezone.utc)
MANIFEST = "a" * 64
RECORD_HASH = "b" * 64


def _seed(session, tenant_id="tenant-a", suffix=""):
    if tenant_id is not None and session.get(Tenant, tenant_id) is None:
        session.add(Tenant(tenant_id=tenant_id, name=tenant_id, slug=tenant_id))
    session.add(Agent(agent_id=f"agent{suffix}", name=f"agent{suffix}", tenant_id=tenant_id))
    session.add(AgentVersion(agent_version_id=f"av{suffix}", agent_id=f"agent{suffix}", version="1", tenant_id=tenant_id))
    session.add(Dataset(dataset_id=f"ds{suffix}", name=f"ds{suffix}", tenant_id=tenant_id))
    session.add(DatasetVersion(dataset_version_id=f"dv{suffix}", dataset_id=f"ds{suffix}", version="1", tenant_id=tenant_id))
    session.add(EvaluationCase(case_id=f"case{suffix}", dataset_version_id=f"dv{suffix}", question="q", tenant_id=tenant_id))
    session.add(EvaluationRun(evaluation_run_id=f"run{suffix}", agent_version_id=f"av{suffix}", dataset_version_id=f"dv{suffix}", tenant_id=tenant_id))
    session.add(
        PersistedEvaluationPlan(
            plan_id=f"plan{suffix}",
            agent_id=f"agent{suffix}",
            agent_type="rag",
            from_agent_version_id="base",
            to_agent_version_id=f"av{suffix}",
            change_id="change",
            strategy_name="s",
            strategy_version="1",
            policy_version="4.0.0-test",
            content_hash="h" * 64,
            plan_payload={},
            tenant_id=tenant_id,
        )
    )
    session.add(
        PersistedPlanExecution(
            execution_id=f"exec{suffix}",
            plan_id=f"plan{suffix}",
            status="completed",
            tenant_id=tenant_id,
            evaluation_run_ids=[f"run{suffix}"],
        )
    )
    session.add(
        PersistedEvidenceBundle(
            bundle_id=f"bundle{suffix}",
            plan_id=f"plan{suffix}",
            execution_id=f"exec{suffix}",
            system_id="system",
            candidate_version_id=f"av{suffix}",
            content_hash="c" * 64,
            tenant_id=tenant_id,
        )
    )
    session.flush()


def _result(outcome=CaseOutcome.PASS, rule=CaseOutcomeRule.ALL_PASSED, codes=()):
    return CaseOutcomeResult(outcome=outcome, rule=rule, judgment=Judgment.SUPPORTED, reason_codes=tuple(codes))


def _decision(validated=True, record_id="record-1", record_hash=RECORD_HASH, reason=None):
    if reason is None:
        reason = ReasonCode.VALIDATED if validated else ReasonCode.RECORD_MISSING
    return JudgeValidationDecision(
        validated=validated,
        reason_code=reason,
        record_id=record_id,
        record_content_hash=record_hash,
        manifest_hash=MANIFEST,
        metric_name="claim_support",
        risk_level="HIGH",
    )


def _record(repository, suffix="", **overrides):
    payload = dict(
        evidence_bundle_id=f"bundle{suffix}",
        evaluation_run_id=f"run{suffix}",
        case_id=f"case{suffix}",
        risk=Risk.HIGH,
        result=_result(),
        judge=None,
        judge_resolved_at=None,
        judge_tenant_id=None,
        details={"claims": 0},
        computed_at=COMPUTED,
    )
    payload.update(overrides)
    return repository.record(**payload)


def _with_judge(decision, tenant_id="tenant-a"):
    return dict(judge=decision, judge_resolved_at=RESOLVED, judge_tenant_id=tenant_id)


def test_record_then_read_back_with_every_field(session):
    _seed(session)
    repository = CaseOutcomeRepository(session)
    row = _record(repository, **_with_judge(_decision(validated=False, record_id=None, record_hash=None)))

    read = repository.get(row.case_outcome_id, tenant_id="tenant-a")
    assert read is row
    assert row.tenant_id == "tenant-a"
    assert row.revision == 1
    assert row.dataset_version_id == "dv"
    assert row.case_outcome_version == CASE_OUTCOME_VERSION
    assert (row.risk, row.outcome, row.outcome_rule) == ("HIGH", "PASS", "all_passed")
    assert row.reason_codes == []
    assert row.judge_manifest_hash == MANIFEST
    assert row.judge_metric_name == "claim_support"
    assert row.judge_risk_level == "HIGH"
    assert row.judge_validated is False
    assert row.judge_reason_code == "RECORD_MISSING"
    assert row.judge_record_id is None and row.judge_record_content_hash is None
    assert row.judge_tenant_id == "tenant-a"
    assert len(row.content_hash) == 64


def test_a_validated_judge_with_a_record_id_and_hash_is_stored(session):
    _seed(session)
    row = _record(CaseOutcomeRepository(session), **_with_judge(_decision()))

    assert row.judge_validated is True
    assert (row.judge_record_id, row.judge_record_content_hash) == ("record-1", RECORD_HASH)


@pytest.mark.parametrize(
    "record_id, record_hash",
    [
        (None, RECORD_HASH),
        ("", RECORD_HASH),
        ("record-1", None),
        ("record-1", "b" * 63),
        ("record-1", "B" * 64),
        ("record-1", "g" * 64),
        ("record-1", "b" * 65),
    ],
)
def test_judge_validated_true_without_a_record_id_and_a_64_hex_hash_is_refused_at_write(session, record_id, record_hash):
    _seed(session)
    repository = CaseOutcomeRepository(session)

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(repository, **_with_judge(_decision(record_id=record_id, record_hash=record_hash)))
    assert session.query(PersistedCaseOutcome).count() == 0


def test_the_database_check_also_refuses_a_validated_row_without_a_record(session):
    _seed(session)
    row = _record(CaseOutcomeRepository(session), **_with_judge(_decision()))
    session.expunge(row)
    columns = {column.name: getattr(row, column.name) for column in PersistedCaseOutcome.__table__.columns}
    columns.update(case_outcome_id="forged", revision=2, judge_record_id=None)

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(PersistedCaseOutcome(**columns))
            session.flush()


@pytest.mark.parametrize(
    "decision",
    [
        _decision(validated=False, record_id="record-1", record_hash=RECORD_HASH),
        _decision(validated=True, reason=ReasonCode.RECORD_MISSING),
        _decision(validated=False, reason=ReasonCode.VALIDATED, record_id=None, record_hash=None),
        dataclasses.replace(_decision(), manifest_hash="short"),
        dataclasses.replace(_decision(), metric_name=""),
        dataclasses.replace(_decision(), risk_level="CRITICAL"),
        dataclasses.replace(_decision(), reason_code="NOT_A_CODE"),
    ],
)
def test_an_inconsistent_judge_proof_is_refused(session, decision):
    _seed(session)

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(CaseOutcomeRepository(session), **_with_judge(decision))


def test_a_judge_proof_needs_a_resolution_time_and_the_row_tenant_scope(session):
    _seed(session)
    repository = CaseOutcomeRepository(session)

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(repository, judge=_decision(), judge_resolved_at=None, judge_tenant_id="tenant-a")
    with pytest.raises(CaseOutcomeIntegrityError):
        _record(repository, judge=_decision(), judge_resolved_at=RESOLVED.replace(tzinfo=None), judge_tenant_id="tenant-a")
    with pytest.raises(CaseOutcomeIntegrityError):
        _record(repository, **_with_judge(_decision(), tenant_id="tenant-b"))
    with pytest.raises(CaseOutcomeIntegrityError):
        _record(repository, judge=None, judge_resolved_at=RESOLVED, judge_tenant_id=None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"risk": "CRITICAL"},
        {"result": dataclasses.replace(_result(), outcome="MAYBE")},
        {"result": dataclasses.replace(_result(), rule="no_rule")},
        {"result": dataclasses.replace(_result(), reason_codes=("not_a_code",))},
        {"result": dataclasses.replace(_result(), version="case-outcome/0")},
        {"computed_at": COMPUTED.replace(tzinfo=None)},
        {"details": {"score": float("nan")}},
        {"details": ["not", "a", "mapping"]},
    ],
)
def test_invalid_outcome_values_are_refused(session, overrides):
    _seed(session)

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(CaseOutcomeRepository(session), **overrides)


def test_a_new_result_for_the_same_case_is_a_new_revision_and_the_first_row_is_unchanged(session):
    _seed(session)
    repository = CaseOutcomeRepository(session)
    first = _record(repository)
    first_hash = first.content_hash
    second = _record(
        repository,
        result=_result(CaseOutcome.REVIEW_REQUIRED, CaseOutcomeRule.REVIEW_REQUIRED, (CaseReasonCode.AGENT_NO_OUTPUT,)),
        computed_at=COMPUTED + timedelta(minutes=1),
    )

    assert (first.revision, second.revision) == (1, 2)
    assert first.content_hash == first_hash and first.outcome == "PASS"
    assert second.reason_codes == ["agent_no_output"]
    assert repository.current("bundle", "run", "case", tenant_id="tenant-a") is second
    assert [row.revision for row in repository.list_for_bundle("bundle", tenant_id="tenant-a")] == [1, 2]


def test_an_identical_retry_returns_the_current_revision(session):
    _seed(session)
    repository = CaseOutcomeRepository(session)
    first = _record(repository)

    again = _record(repository, computed_at=COMPUTED + timedelta(seconds=5))

    assert again is first
    assert session.query(PersistedCaseOutcome).count() == 1


def test_the_id_is_derived_from_the_bundle_run_case_and_revision(session):
    _seed(session)
    _seed(session, suffix="-2")
    repository = CaseOutcomeRepository(session)

    one = _record(repository)
    two = _record(repository, suffix="-2")

    assert len(one.case_outcome_id) == 64 and one.case_outcome_id != two.case_outcome_id


@pytest.mark.parametrize(
    "overrides",
    [
        {"evidence_bundle_id": "missing"},
        {"evaluation_run_id": "missing"},
        {"case_id": "missing"},
        {"evaluation_run_id": "run-2"},
        {"case_id": "case-2"},
    ],
)
def test_unknown_or_unrelated_parents_are_refused(session, overrides):
    _seed(session)
    _seed(session, suffix="-2")

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(CaseOutcomeRepository(session), **overrides)


def test_a_run_without_the_case_dataset_version_is_refused(session):
    _seed(session)
    session.execute(text("UPDATE evaluation_runs SET dataset_version_id = NULL WHERE evaluation_run_id = 'run'"))
    session.expire_all()

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(CaseOutcomeRepository(session))


def test_parents_owned_by_different_tenants_are_refused(session):
    _seed(session)
    session.add(Tenant(tenant_id="tenant-b", name="tenant-b", slug="tenant-b"))
    session.flush()
    session.execute(text("UPDATE evaluation_cases SET tenant_id = 'tenant-b' WHERE case_id = 'case'"))
    session.expire_all()

    with pytest.raises(CaseOutcomeIntegrityError):
        _record(CaseOutcomeRepository(session))


def test_a_tampered_stored_row_fails_verification_on_every_read(session):
    _seed(session)
    repository = CaseOutcomeRepository(session)
    row = _record(repository)
    session.flush()
    session.execute(text("UPDATE case_outcomes SET outcome = 'FAIL' WHERE case_outcome_id = :id"), {"id": row.case_outcome_id})
    session.expire_all()

    with pytest.raises(CaseOutcomeIntegrityError):
        repository.get(row.case_outcome_id, tenant_id="tenant-a")
    with pytest.raises(CaseOutcomeIntegrityError):
        repository.current("bundle", "run", "case", tenant_id="tenant-a")
    with pytest.raises(CaseOutcomeIntegrityError):
        repository.list_for_bundle("bundle", tenant_id="tenant-a")


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE case_outcomes SET judge_validated = 0, judge_reason_code = 'RECORD_MISSING'",
        "UPDATE case_outcomes SET judge_record_content_hash = 'd' || substr(judge_record_content_hash, 2)",
        "UPDATE case_outcomes SET dataset_version_id = 'dv-2'",
        "UPDATE case_outcomes SET tenant_id = NULL, judge_tenant_id = NULL",
    ],
)
def test_tampered_judge_proof_and_scope_fields_fail_verification(session, statement):
    _seed(session)
    _seed(session, suffix="-2")
    repository = CaseOutcomeRepository(session)
    row = _record(repository, **_with_judge(_decision()))
    session.flush()
    session.execute(text(statement))
    session.expire_all()

    with pytest.raises(CaseOutcomeIntegrityError):
        repository.verified(session.get(PersistedCaseOutcome, row.case_outcome_id))


def test_reads_require_an_explicit_scope_and_never_cross_tenants(session):
    _seed(session)
    _seed(session, tenant_id="tenant-b", suffix="-b")
    repository = CaseOutcomeRepository(session)
    row = _record(repository)

    with pytest.raises(ValueError):
        repository.get(row.case_outcome_id)
    with pytest.raises(ValueError):
        repository.get(row.case_outcome_id, tenant_id="tenant-a", unowned=True)
    assert repository.get(row.case_outcome_id, tenant_id="tenant-b") is None
    assert repository.get(row.case_outcome_id, unowned=True) is None
    assert repository.current("bundle", "run", "case", tenant_id="tenant-b") is None
    assert repository.list_for_bundle("bundle", tenant_id="tenant-b") == []


def test_unowned_rows_are_read_only_through_the_unowned_scope(session):
    _seed(session, tenant_id=None)
    repository = CaseOutcomeRepository(session)
    row = _record(repository)

    assert row.tenant_id is None
    assert repository.get(row.case_outcome_id, unowned=True) is row
    assert repository.get(row.case_outcome_id, tenant_id="tenant-a") is None


def test_the_repository_is_append_only():
    public = {name for name in dir(CaseOutcomeRepository) if not name.startswith("_")}

    assert public == {"current", "get", "list_for_bundle", "record", "verified"}


def test_absent_rows_read_as_none(session):
    repository = CaseOutcomeRepository(session)

    assert repository.get("missing", tenant_id="tenant-a") is None
    assert repository.current("b", "r", "c", tenant_id="tenant-a") is None
    assert repository.list_for_bundle("b", tenant_id="tenant-a") == []
