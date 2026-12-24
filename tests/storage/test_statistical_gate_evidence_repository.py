from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.storage.models import (
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    StatisticalGateEvidenceRecord,
    Tenant,
)
from ai_eval_platform.storage.repositories import (
    StatisticalGateEvidenceIntegrityError,
    StatisticalGateEvidenceRepository,
)

CREATED = datetime(2026, 12, 22, tzinfo=timezone.utc)


def _report(estimate=-0.01):
    return {"method_version": "paired-gate/2", "metrics": [{"metric_name": "exact_match", "estimate": estimate}]}


def _seed(session, tenant_id=None):
    if tenant_id is not None:
        session.add(Tenant(tenant_id=tenant_id, name=tenant_id, slug=tenant_id))
    session.add(
        PersistedEvaluationPlan(
            plan_id="plan-1",
            agent_id="agent-1",
            agent_type="rag",
            from_agent_version_id="base-1",
            to_agent_version_id="cand-1",
            change_id="change-1",
            strategy_name="s",
            strategy_version="1",
            policy_version="3.0.0-test",
            content_hash="h" * 64,
            plan_payload={},
        )
    )
    session.add(PersistedPlanExecution(execution_id="exec-1", plan_id="plan-1", status="completed", tenant_id=tenant_id, evaluation_run_ids=["run-b", "run-c"]))
    session.flush()


def _create(repository, report=None, **overrides):
    report = report if report is not None else _report()
    payload = dict(
        execution_id="exec-1",
        policy_version="3.0.0-test",
        policy_content_hash="p" * 64,
        method_version="paired-gate/2",
        candidate_version_id="cand-1",
        baseline_version_id="base-1",
        evaluation_run_ids=("run-b", "run-c"),
        report=report,
        content_hash=content_hash(report),
        created_at=CREATED,
    )
    payload.update(overrides)
    return repository.create(**payload)


def test_create_then_read_back(session):
    _seed(session)
    repository = StatisticalGateEvidenceRepository(session)
    record = _create(repository)

    assert repository.get(record.statistical_gate_evidence_id) is record
    assert repository.get_for_execution("exec-1") is record
    assert record.content_hash == content_hash(_report())
    assert record.evaluation_run_ids == ["run-b", "run-c"]
    assert repository.verified(record) is record


def test_the_id_is_derived_from_the_execution(session):
    _seed(session)
    record = _create(StatisticalGateEvidenceRepository(session))

    assert len(record.statistical_gate_evidence_id) == 64
    assert record.statistical_gate_evidence_id == content_hash({"execution_id": "exec-1", "kind": "statistical_gate_evidence"})


def test_tenant_is_copied_from_the_execution(session):
    _seed(session, tenant_id="tenant-a")
    record = _create(StatisticalGateEvidenceRepository(session))

    assert record.tenant_id == "tenant-a"


def test_a_retry_with_the_same_content_returns_the_existing_row(session):
    _seed(session)
    repository = StatisticalGateEvidenceRepository(session)
    first = _create(repository)
    second = _create(repository, created_at=datetime(2027, 1, 1, tzinfo=timezone.utc))

    assert second is first
    assert session.query(StatisticalGateEvidenceRecord).count() == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"report": _report(estimate=-0.02)},
        {"policy_version": "3.0.1-test"},
        {"policy_content_hash": "q" * 64},
        {"candidate_version_id": "cand-2"},
        {"baseline_version_id": "base-2"},
        {"evaluation_run_ids": ("run-b",)},
    ],
)
def test_a_retry_with_different_content_is_refused(session, overrides):
    _seed(session)
    repository = StatisticalGateEvidenceRepository(session)
    _create(repository)

    with pytest.raises(StatisticalGateEvidenceIntegrityError):
        _create(repository, **overrides)


def test_a_hash_that_does_not_match_the_report_is_refused(session):
    _seed(session)

    with pytest.raises(StatisticalGateEvidenceIntegrityError):
        _create(StatisticalGateEvidenceRepository(session), content_hash="0" * 64)


def test_an_unknown_execution_is_refused(session):
    with pytest.raises(StatisticalGateEvidenceIntegrityError):
        _create(StatisticalGateEvidenceRepository(session))


def test_a_tampered_stored_report_fails_verification(session):
    _seed(session)
    repository = StatisticalGateEvidenceRepository(session)
    record = _create(repository)
    record.report = _report(estimate=0.5)

    with pytest.raises(StatisticalGateEvidenceIntegrityError):
        repository.verified(record)


def test_the_repository_is_insert_only():
    public = {name for name in dir(StatisticalGateEvidenceRepository) if not name.startswith("_")}

    assert public == {"create", "get", "get_for_execution", "verified"}


def test_absent_rows_read_as_none(session):
    repository = StatisticalGateEvidenceRepository(session)

    assert repository.get("missing") is None
    assert repository.get_for_execution("missing") is None
