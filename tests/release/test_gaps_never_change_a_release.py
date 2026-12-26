"""Profiles, unregistered events and gaps leave hashes, metrics and decisions as they were."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, func, select

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.monitoring_integration import load_run_monitoring_context
from ai_eval_platform.policy.engine import PolicyRules, rules_content_hash
from ai_eval_platform.release.matrix import build_expected_matrix
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.statistics.event_telemetry import EventTelemetryStatisticsService
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import (
    Base,
    CoverageGapOccurrence,
    EvaluationResult,
    EvaluationRun,
    Event,
    PolicyDecision,
    Run,
)
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.gap_support import document, encoded
from tests.ingestion.test_ingestion_db import make_session_scope
from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.release.semantics4_support import NOW, Invoker, evaluators, plan4, release, rules4, seed
from tests.release.test_statistical_gate_release import _gated_rules, _plan

SEMANTICS = [
    pytest.param(PolicyRules, build_plan, (
        "30e70e3db2fb30e1f58e4fff31630e8e7c80348cbbb19502215383e515172685",
        "d76dc7a0de24e4e87998514b8dec3f26f7b8b3b086780d77d03cf107fb190389",
        "1fecbb552499e3bfaa93d744e963a7620778425045d131c928418a918e3d3873",
    ), id="2.0.0"),
    pytest.param(_gated_rules, _plan, (
        "e1b22efbf5f43051a4d47c55cc8cf58b9ff01e082c2edb90ed1273471486d99d",
        "70f2d4ba271b857790d4271db865ed1d51dbb0dd8458e38bbfa7cf4c504654df",
        "f8ab4f76910e12a281234a3217f110648473987b13422b11829e3b0875bb69c3",
    ), id="3.0.0"),
    pytest.param(rules4, plan4, (
        "d9843dc07142003c58007208307532c547fc71be13b6a66e30799d6a97bbb694",
        "c29f241fb61ee3206ba83bf2ecb432cecf15099dc878d2071c2c7889ba91a43f",
        "cfdd500b929461feb87ca905b1d845bfaef3ab25403b8de0ee08e974fc1edb82",
    ), id="4.0.0"),
]


@pytest.mark.parametrize(("rules", "plan", "golden"), SEMANTICS)
def test_the_rules_matrix_and_plan_hashes_are_those_recorded_before_this_phase(rules, plan, golden):
    built_rules, built_plan = rules(), plan()
    matrix = build_expected_matrix(
        built_plan, execution_id="golden",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        policy_content_hash=rules_content_hash(built_rules),
    )
    assert (
        rules_content_hash(built_rules),
        matrix.content_hash,
        content_hash(built_plan.model_dump(mode="json")),
    ) == golden


class NoisyInvoker(Invoker):
    def __init__(self, session_factory):
        super().__init__()
        self.session_factory = session_factory

    def invoke(self, **kwargs):
        with self.session_factory() as session:
            run_id = session.scalar(select(Run.run_id).where(Run.status == "running"))
            for number in (1, 2):
                item = document(
                    f"{run_id[:30]}:x{number}", "demo.model_output",
                    {"latency_ms": 9_999, "output_tokens": 9_999, "content": "wrong"},
                    run_id=run_id, producer_id="adapter",
                )
                event = EventValidator().validate(encoded(item)).event
                EventRepository(session).insert_from_envelope(event)
        return super().invoke(**kwargs)


def _measured(session_factory):
    with session_factory() as session:
        versions = dict(
            session.execute(select(EvaluationRun.evaluation_run_id, EvaluationRun.agent_version_id)).all()
        )
        return sorted(
            (versions[row.evaluation_run_id], row.case_id, row.metric_name, row.score,
             row.passed, str((row.metrics or {}).get("status")), str((row.metrics or {}).get("value")))
            for row in session.scalars(select(EvaluationResult))
        )


def _release(session_factory, rules, plan, invoker, *, profile):
    seed(session_factory, n=30)
    if profile:
        with session_factory() as session:
            for version in (BASELINE_VERSION, CANDIDATE_VERSION):
                AgentProfileRepository(session).create(
                    version, AgentProfile(profile_version="1", visibility_level="V0")
                )
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators()),
        rules=rules, clock=lambda: NOW,
    )
    _bundle, decision = release(service, plan, "gap-proof")
    with session_factory() as session:
        row = session.get(PolicyDecision, decision.decision_id)
        return (
            decision.outcome, decision.rule_id, tuple(decision.reasons),
            decision.decision_semantics_version, row.policy_version_id is None,
        )


@pytest.fixture()
def second_factory(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'second.db'}", future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    yield make_session_scope(engine)
    engine.dispose()


@pytest.mark.parametrize(("rules", "plan", "golden"), SEMANTICS)
def test_unregistered_events_and_profiles_change_no_metric_and_no_decision(
    session_factory, second_factory, rules, plan, golden
):
    quiet = _release(session_factory, rules(), plan(), Invoker(), profile=False)
    noisy = _release(second_factory, rules(), plan(), NoisyInvoker(second_factory), profile=True)

    assert noisy == quiet
    assert _measured(second_factory) == _measured(session_factory)
    with second_factory() as session:
        runs = session.scalar(select(func.count()).select_from(Run))
        marked = session.scalar(
            select(func.count()).select_from(Event).where(Event.registration == "UNREGISTERED")
        )
        recorded = session.scalar(
            select(func.count()).select_from(CoverageGapOccurrence)
            .where(CoverageGapOccurrence.kind == "EVENT_UNREGISTERED")
        )
        assert runs == 60 and marked == recorded == 2 * runs
        assert set(session.scalars(select(Run.completeness))) == {"UNKNOWN"}
    with session_factory() as session:
        assert set(session.scalars(select(Run.completeness))) == {"COMPLETE"}


def test_more_than_a_page_of_unregistered_events_hides_no_metric_input(session_factory, seeded):
    with session_factory() as session:
        session.add(
            Run(run_id="run-1", agent_id="agent-1", agent_version_id=CANDIDATE_VERSION, status="completed")
        )
        session.flush()
        repository = EventRepository(session)
        session.add_all([
            Event(
                event_id=f"u-{number:04d}", schema_version="1.1", system_id="s", run_id="run-1",
                sequence_number=number, event_type="demo.step", producer_id="a-first",
                evidence_basis="CLAIMED", registration="UNREGISTERED", payload={},
            )
            for number in range(1, 1202)
        ])
        session.flush()
        for number, name in ((1, "tool_called"), (2, "tool_completed")):
            payload = {"tool_id": "t", "tool_name": "t", "call_id": "c"}
            if number == 2:
                payload |= {
                    "success": True, "latency_ms": 5, "result": "r", "error_code": None,
                    "tool_version": "1", "unknown_fields": ["error_code"],
                }
            item = document(
                f"t-{number}", name, payload, sequence_number=number, producer_id="z-last",
                parent_event_id="u-1201" if number == 1 else None,
                schema_version="1.1",
            )
            result = EventValidator().validate(encoded(item))
            repository.insert_from_envelope(result.event)

    with session_factory() as session:
        repository = EventRepository(session)
        assert len(repository.list_for_run("run-1")) == 1000
        assert [e.event_id for e in repository.list_for_run("run-1", registered_only=True)] == ["t-1", "t-2"]
        context = load_run_monitoring_context("run-1", session)
        assert [call.tool_name for call in context.tool_calls] == ["t"]
        (summary,) = EventTelemetryStatisticsService(session).summarize_run("run-1")
        assert (summary.metric_name, summary.source_event_ids) == ("latency_ms", ("t-2",))
