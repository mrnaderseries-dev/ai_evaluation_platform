from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.domain import EvaluationStatus, measurement_status
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    AgentToolCall,
    EvaluationPlanExecutor,
    _agent_steps,
)
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.policy.rule_catalog import PolicyOutcome
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.schemas.events.lifecycle_events import input_sha256
from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun, Event, Run

from tests.release.conftest import CANDIDATE_VERSION, build_plan
from tests.release.semantics4_support import (
    NOW,
    Invoker,
    case_rows,
    evaluators,
    plan4,
    release,
    rules4,
    seed,
)
from tests.release.test_statistical_gate_release import _gated_rules, _plan

REFUSED_INDEX = 1
REFUSED_QUESTION = f"What is {REFUSED_INDEX} + {REFUSED_INDEX}?"


class RefusingInvoker(Invoker):
    def __init__(self, refused=()):
        super().__init__()
        self.refused = frozenset(refused)

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        answer = super().invoke(
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            agent_version=agent_version,
            question=question,
        )
        index = int(question.split()[2])
        if (agent_version_id, index) not in self.refused:
            return answer
        return dataclasses.replace(answer, stop_reason=StopReason.AGENT_REFUSED)


def _service(session_factory, rules, refused):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(
            invoker=RefusingInvoker(refused), evaluators=evaluators()
        ),
        rules=rules,
        clock=lambda: NOW,
    )


SEMANTICS = [
    (PolicyRules, build_plan, "2.0.0"),
    (_gated_rules, _plan, "3.0.0"),
    (rules4, plan4, "4.0.0"),
]


def _refused_run_ids(session):
    return [
        event.run_id
        for event in session.scalars(select(Event).where(Event.event_type == "run_started"))
        if event.payload["input_sha256"] == input_sha256(REFUSED_QUESTION)
    ]


def _refused_results(session_factory):
    with session_factory() as session:
        run_ids = set(
            session.scalars(
                select(Run.run_id).where(
                    Run.agent_version_id == CANDIDATE_VERSION,
                    Run.run_id.in_(_refused_run_ids(session)),
                )
            )
        )
        return [
            row
            for row in session.scalars(select(EvaluationResult))
            if row.run_id in run_ids
        ]


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"), SEMANTICS, ids=[s[2] for s in SEMANTICS]
)
def test_a_candidate_that_refuses_one_case_with_the_expected_text_is_not_allowed(
    session_factory, rules, plan_builder, version
):
    seed(session_factory)
    release_service = _service(
        session_factory, rules(), {(CANDIDATE_VERSION, REFUSED_INDEX)}
    )

    _bundle, decision = release(release_service, plan_builder(), f"refused-{version}")

    assert decision.decision_semantics_version == version
    assert decision.outcome is not PolicyOutcome.ALLOWED

    refused = _refused_results(session_factory)
    assert refused
    for row in refused:
        assert row.passed is not True
        if row.passed is None:
            assert row.score is None
            assert measurement_status(row.metrics) is EvaluationStatus.UNAVAILABLE
            assert row.failure_category == "AGENT_REFUSED"
    exact = [row for row in refused if row.metric_name == "exact_match"]
    assert len(exact) == 1 and exact[0].score is None


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"), SEMANTICS, ids=[s[2] for s in SEMANTICS]
)
def test_the_same_candidate_without_the_refusal_is_allowed(
    session_factory, rules, plan_builder, version
):
    seed(session_factory)
    release_service = _service(session_factory, rules(), set())

    _bundle, decision = release(release_service, plan_builder(), f"answered-{version}")

    assert decision.decision_semantics_version == version
    assert decision.outcome is PolicyOutcome.ALLOWED


def test_under_4_0_0_a_refused_case_is_never_a_resolved_pass_even_with_partial_coverage(
    session_factory,
):
    seed(session_factory)
    release_service = _service(
        session_factory, rules4(low=0.9), {(CANDIDATE_VERSION, REFUSED_INDEX)}
    )

    bundle, _decision = release(release_service, plan4(), "refused-4-partial")

    with session_factory() as session:
        candidate_runs = set(
            session.scalars(
                select(EvaluationRun.evaluation_run_id).where(
                    EvaluationRun.agent_version_id == CANDIDATE_VERSION
                )
            )
        )
    refused_case = [
        row
        for row in case_rows(session_factory, bundle.bundle_id)
        if row.case_id == f"case-{REFUSED_INDEX:03d}"
        and row.evaluation_run_id in candidate_runs
    ]
    assert refused_case
    assert {row.outcome for row in refused_case} == {"INCONCLUSIVE"}


TOOL_CALLS = 600
REFUSED_OUTCOMES = {
    "2.0.0": PolicyOutcome.BLOCKED,
    "3.0.0": PolicyOutcome.INCONCLUSIVE,
    "4.0.0": PolicyOutcome.INCONCLUSIVE,
}


class BusyInvoker(RefusingInvoker):
    def __init__(self, refused=(), *, calls):
        super().__init__(refused)
        self.calls = calls

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        answer = super().invoke(
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            agent_version=agent_version,
            question=question,
        )
        if question != REFUSED_QUESTION or agent_version_id != CANDIDATE_VERSION:
            return answer
        return dataclasses.replace(
            answer,
            tool_calls=tuple(
                AgentToolCall(name="search", arguments={"q": n}, result="r", latency_ms=1)
                for n in range(self.calls)
            ),
        )


def _reported(run, answer):
    entries = []

    def add(event_type, payload):
        number = len(entries) + 1
        entries.append(
            {
                "event_id": f"{run.run_id}-{number}",
                "event_type": event_type,
                "timestamp": NOW.isoformat(),
                "sequence_number": number,
                "parent_event_id": run.started_event_id,
                "payload": payload,
            }
        )

    for event_type, payload in _agent_steps(
        run_id=run.run_id, answer=answer
    ):
        add(event_type, payload)
    return tuple(entries)


class ReportingInvoker(BusyInvoker):
    accepts_run_context = True

    def invoke(self, *, agent_id, agent_version_id, agent_version, question, run):
        answer = super().invoke(
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            agent_version=agent_version,
            question=question,
        )
        return AgentAnswer(
            content=answer.content,
            latency_ms=answer.latency_ms,
            stop_reason=answer.stop_reason,
            events=_reported(run, answer),
        )


def _busy_release(session_factory, invoker, rules, plan_builder, name):
    seed(session_factory)
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=invoker, evaluators=evaluators()),
        rules=rules(),
        clock=lambda: NOW,
    )
    return release(service, plan_builder(), name)[1]


def _event_count(session_factory):
    with session_factory() as session:
        return session.scalar(
            select(func.count())
            .select_from(Event)
            .join(Run, Run.run_id == Event.run_id)
            .where(
                Run.agent_version_id == CANDIDATE_VERSION,
                Run.run_id.in_(_refused_run_ids(session)),
            )
        )


@pytest.mark.parametrize(
    ("invoker", "calls"),
    [(BusyInvoker, 10), (BusyInvoker, TOOL_CALLS), (ReportingInvoker, TOOL_CALLS)],
)
@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"), SEMANTICS, ids=[s[2] for s in SEMANTICS]
)
def test_a_refusal_is_seen_however_many_tool_calls_came_before_it(
    session_factory, rules, plan_builder, version, invoker, calls
):
    decision = _busy_release(
        session_factory,
        invoker({(CANDIDATE_VERSION, REFUSED_INDEX)}, calls=calls),
        rules,
        plan_builder,
        f"busy-{version}",
    )

    assert _event_count(session_factory) > 2 * calls
    assert decision.decision_semantics_version == version
    assert decision.outcome is REFUSED_OUTCOMES[version]
    refused = _refused_results(session_factory)
    assert refused and all(row.passed is not True for row in refused)


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"), SEMANTICS, ids=[s[2] for s in SEMANTICS]
)
def test_a_long_run_without_a_refusal_is_still_allowed(
    session_factory, rules, plan_builder, version
):
    decision = _busy_release(
        session_factory, BusyInvoker(calls=TOOL_CALLS), rules, plan_builder, f"long-{version}"
    )

    assert decision.decision_semantics_version == version
    assert decision.outcome is PolicyOutcome.ALLOWED
