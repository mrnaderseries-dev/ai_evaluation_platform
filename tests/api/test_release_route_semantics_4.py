from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.api.evaluations import _decision_response
from ai_eval_platform.api.release_routes import _status as execution_status
from ai_eval_platform.ingestion.outbox import release_decision_event
from ai_eval_platform.policy.rule_catalog import SUPPORTED_DECISION_SEMANTICS_VERSIONS, PolicyOutcome
from ai_eval_platform.storage.models import Base, OutboxEvent, PolicyDecision

from tests.release.semantics4_support import plan4, release, rules4, seed, service


@pytest.fixture()
def sessions():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)

    @contextmanager
    def factory():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        yield factory
    finally:
        engine.dispose()


class _Execution:
    status = "completed"
    evaluation_run_ids = ()


def _decision(outcome, version, rule_id="all_requirements_satisfied"):
    return PolicyDecision(outcome=outcome, decision_semantics_version=version, rule_id=rule_id)


def test_the_supported_set_includes_4_0_0():
    assert SUPPORTED_DECISION_SEMANTICS_VERSIONS == frozenset({"1.0.0", "2.0.0", "3.0.0", "4.0.0", "5.0.0"})


def test_a_catalog_consistent_4_0_0_allowed_decision_is_reported_allowed():
    assert execution_status(_Execution(), _decision("allowed", "4.0.0")) == "allowed"


@pytest.mark.parametrize(
    "rule_id",
    ["candidate_case_failures", "case_outcome_failed", "dataset_not_fully_classified", "case_risk_coverage_insufficient", "pass_rate_regression", None],
)
def test_a_4_0_0_allowed_decision_must_match_the_4_0_0_catalog(rule_id):
    assert execution_status(_Execution(), _decision("allowed", "4.0.0", rule_id)) == "failed"


def test_3_0_0_is_still_catalog_checked_and_2_0_0_is_unchanged():
    assert execution_status(_Execution(), _decision("allowed", "3.0.0")) == "allowed"
    assert execution_status(_Execution(), _decision("allowed", "3.0.0", "metric_noninferiority_not_shown")) == "failed"
    assert execution_status(_Execution(), _decision("allowed", "3.0.0", "dataset_not_fully_classified")) == "failed"
    assert execution_status(_Execution(), _decision("allowed", "2.0.0")) == "allowed"
    assert execution_status(_Execution(), PolicyDecision(outcome="allowed", decision_semantics_version="2.0.0")) == "allowed"


@pytest.mark.parametrize("version", ["1.0.0", "4.0.1", "6.0.0", "9.9.9", None])
def test_other_versions_are_still_failed(version):
    assert execution_status(_Execution(), _decision("allowed", version)) == "failed"


@pytest.mark.parametrize("outcome", ["blocked", "review", "inconclusive"])
def test_non_allowed_4_0_0_outcomes_map_directly(outcome):
    assert execution_status(_Execution(), _decision(outcome, "4.0.0", "case_outcome_inconclusive")) == outcome


def test_the_outbox_payload_passes_4_0_0_through_unchanged():
    _event_id, payload = release_decision_event(
        decision_id="d-4",
        execution_id="e-4",
        plan_id="p-4",
        evidence_bundle_id="b-4",
        outcome="inconclusive",
        rule_id="case_outcome_inconclusive",
        reasons=("r",),
        missing_requirements=(),
        policy_name="default",
        policy_version="4.0.0-x",
        policy_content_hash="0" * 64,
        candidate_version_id="v2",
        baseline_version_id="v1",
        evidence_ids=(),
        decided_at=datetime(2026, 12, 24, tzinfo=timezone.utc),
        decision_semantics_version="4.0.0",
        rule_category="measurement_trust",
    )
    assert (payload["decision_semantics_version"], payload["rule_id"], payload["rule_category"]) == (
        "4.0.0", "case_outcome_inconclusive", "measurement_trust",
    )
    assert json.loads(json.dumps(payload))["decision_semantics_version"] == "4.0.0"


def test_a_real_4_0_0_decision_reaches_the_api_and_the_outbox_unchanged(sessions):
    seed(sessions)
    _bundle, decision = release(service(sessions, rules4()), plan4(), "api-v4")
    assert decision.outcome is PolicyOutcome.ALLOWED

    with sessions() as session:
        row = session.get(PolicyDecision, decision.decision_id)
        response = _decision_response(session, row)
        outbox = session.scalar(select(OutboxEvent).where(OutboxEvent.aggregate_id == decision.decision_id))

    assert row.decision_semantics_version == "4.0.0"
    assert (response.decision_semantics_version, response.rule_id, response.rule_category) == (
        "4.0.0", "all_requirements_satisfied", "acceptance",
    )
    dumped = response.model_dump(mode="json")
    assert dumped["decision_semantics_version"] == "4.0.0" and dumped["outcome"] == "allowed"
    assert (outbox.payload["decision_semantics_version"], outbox.payload["rule_category"]) == ("4.0.0", "acceptance")
    assert execution_status(_Execution(), row) == "allowed"
