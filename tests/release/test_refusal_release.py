from __future__ import annotations

import dataclasses

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.domain import EvaluationStatus, measurement_status
from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.policy.rule_catalog import PolicyOutcome
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun, Run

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


def _refused_results(session_factory):
    with session_factory() as session:
        run_ids = set(
            session.scalars(
                select(Run.run_id).where(
                    Run.agent_version_id == CANDIDATE_VERSION,
                    Run.input_text == REFUSED_QUESTION,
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
