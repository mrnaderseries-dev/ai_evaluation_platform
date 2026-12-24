from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.policy.engine import (
    ENV_METRIC_THRESHOLDS,
    PolicyRules,
    rules_content_hash,
    rules_from_environment,
)
from ai_eval_platform.release import (
    CompletionBarrierError,
    PinnedPolicyError,
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    PersistedPlanExecution,
    PolicyDecision,
    PolicyVersion,
)

from tests.release.conftest import engine, seeded, session_factory  # noqa: F401
from tests.release.test_release_slice import correct_answers, make_service
from tests.release.conftest import build_plan


class CrashingExecutor:
    def execute(self, *, plan, execution_id, session_factory):
        raise RuntimeError("worker process crashed before evaluation")


class ResumableFixtureExecutor(FixtureAgentExecutor):
    def resume(
        self,
        *,
        plan,
        execution_id,
        session_factory,
        evaluation_run_ids=(),
    ):
        return self.execute(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
        )


def _pin_a_then_crash(session_factory, rules_a: PolicyRules) -> str:
    plan = build_plan()
    crashing = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=CrashingExecutor(),
        rules=rules_a,
    )
    crashing.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError):
        crashing.execute_plan(plan.plan_id, idempotency_key="pinned-crash")

    with session_factory() as session:
        execution = session.scalar(
            select(PersistedPlanExecution).where(
                PersistedPlanExecution.plan_id == plan.plan_id
            )
        )
        assert execution is not None
        return str(execution.execution_id)


def test_execution_pinned_under_a_is_resumed_and_decided_under_a_when_process_runs_b(
    session_factory, seeded
):
    rules_a = rules_from_environment({})
    rules_b = rules_from_environment(
        {ENV_METRIC_THRESHOLDS: "groundedness=0.99"}
    )
    assert rules_b != rules_a
    execution_id = _pin_a_then_crash(session_factory, rules_a)

    service_b = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=ResumableFixtureExecutor(answers=correct_answers()),
        rules=rules_b,
    )
    result = service_b.resume_execution(execution_id)

    assert result.outcome == "allowed"
    with session_factory() as session:
        versions = list(session.scalars(select(PolicyVersion)))
        assert [row.version for row in versions] == [rules_a.policy_version]
        assert versions[0].content_hash == rules_content_hash(rules_a)

        decision = session.scalar(
            select(PolicyDecision).where(
                PolicyDecision.policy_decision_id == result.decision_id
            )
        )
        assert decision is not None
        assert decision.policy_version_id == versions[0].policy_version_id
        assert decision.details["policy_content_hash"] == rules_content_hash(
            rules_a
        )
        assert decision.details["metric_thresholds"] == {}
        assert decision.details["ungated_metrics"] == sorted(
            rules_a.ungated_metrics
        )


def test_a_tampered_persisted_ruleset_fails_resume_closed(
    session_factory, seeded
):
    rules_a = rules_from_environment({})
    execution_id = _pin_a_then_crash(session_factory, rules_a)

    with session_factory() as session:
        row = session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.version == rules_a.policy_version
            )
        )
        assert row is not None
        tampered = dict(row.rules)
        tampered["regression_tolerance"] = 0.5
        row.rules = tampered

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=ResumableFixtureExecutor(answers=correct_answers()),
        rules=rules_a,
    )

    with pytest.raises(PinnedPolicyError, match="content hash"):
        service.resume_execution(execution_id)

    with session_factory() as session:
        assert list(session.scalars(select(PolicyDecision))) == []


def test_a_tampered_persisted_ruleset_is_refused_by_the_decision_barrier(
    session_factory, seeded
):
    rules_a = rules_from_environment({})
    service = make_service(
        session_factory, answers=correct_answers(), rules=rules_a
    )
    result = service.run(build_plan(), idempotency_key="tampered-rules-decide")

    with session_factory() as session:
        row = session.scalar(
            select(PolicyVersion).where(
                PolicyVersion.version == rules_a.policy_version
            )
        )
        assert row is not None
        tampered = dict(row.rules)
        tampered["regression_tolerance"] = 0.5
        row.rules = tampered

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.decide(result.bundle_id)

    assert (
        "matrix.persisted_policy_version"
        in excinfo.value.unmet_requirements
    )
