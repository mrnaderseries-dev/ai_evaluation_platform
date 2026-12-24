"""Part D2: a plan that declares claim_support is refused under 2.0.0 and 3.0.0, before any agent call."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.metric_semantics import CASE_OUTCOME_EVIDENCE_METRICS
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService, TriggerNotReady
from ai_eval_platform.planning.strategies import AGENTIC_RAG_REQUIREMENT_METRICS
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.release.plan_admission import case_outcome_metric_refusal
from ai_eval_platform.release.service import ReleaseEvaluationService, ReleaseExecutionError
from ai_eval_platform.storage.models import PersistedEvaluationPlan, PersistedPlanExecution

from tests.policy.test_decision_semantics_4_engine import rules4
from tests.release.conftest import build_plan
from tests.release.test_statistical_gate_release import _gated_rules, _plan


class SpyExecutor:
    def __init__(self):
        self.calls = 0

    def execute(self, **_kwargs):
        self.calls += 1
        raise AssertionError("the executor must not be called")


def _with_claim_support(plan):
    first, *rest = plan.requirements
    widened = first.model_copy(update={"required_metrics": tuple(first.required_metrics) + ("claim_support",)})
    return plan.model_copy(update={"requirements": (widened, *rest)})


def _count(session_factory, model):
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def test_the_case_outcome_evidence_metric_set_is_exactly_claim_support():
    assert CASE_OUTCOME_EVIDENCE_METRICS == frozenset({"claim_support"})


def test_no_planning_strategy_declares_a_case_outcome_evidence_metric():
    declared = {metric for metrics in AGENTIC_RAG_REQUIREMENT_METRICS.values() for metric in metrics}
    assert not declared & CASE_OUTCOME_EVIDENCE_METRICS
    assert case_outcome_metric_refusal(build_plan(), PolicyRules()) is None
    assert case_outcome_metric_refusal(_plan(), _gated_rules()) is None


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"),
    [(PolicyRules(), build_plan, "2.0.0"), (_gated_rules(), _plan, "3.0.0")],
    ids=["2.0.0", "3.0.0"],
)
def test_the_refusal_names_the_metric_and_the_semantics_version(rules, plan_builder, version):
    reason = case_outcome_metric_refusal(_with_claim_support(plan_builder()), rules)
    assert reason is not None
    assert "claim_support" in reason and version in reason


def test_4_0_0_rules_would_admit_the_metric():
    plan = _with_claim_support(build_plan()).model_copy(update={"policy_version": "4.0.0-test"})
    assert case_outcome_metric_refusal(plan, rules4()) is None


@pytest.mark.parametrize(
    ("rules", "plan_builder"),
    [(PolicyRules(), build_plan), (_gated_rules(), _plan)],
    ids=["2.0.0", "3.0.0"],
)
def test_the_release_service_refuses_before_any_execution_or_agent_call(session_factory, seeded, rules, plan_builder):
    executor = SpyExecutor()
    service = ReleaseEvaluationService(session_factory=session_factory, executor=executor, rules=rules)
    with pytest.raises(ReleaseExecutionError) as excinfo:
        service.run(_with_claim_support(plan_builder()), idempotency_key="d2-refused")
    assert "claim_support" in str(excinfo.value)
    assert executor.calls == 0
    assert _count(session_factory, PersistedPlanExecution) == 0


@pytest.mark.parametrize(
    ("rules", "plan_builder"),
    [(PolicyRules(), build_plan), (_gated_rules(), _plan)],
    ids=["2.0.0", "3.0.0"],
)
def test_the_api_trigger_refuses_before_persisting_the_plan_or_a_job(session_factory, seeded, rules, plan_builder):
    service = ApiTriggerService(session_factory=session_factory, invoker=None, rules=rules)
    with pytest.raises(TriggerNotReady) as excinfo:
        service.begin(_with_claim_support(plan_builder()))
    assert "claim_support" in str(excinfo.value)
    assert _count(session_factory, PersistedEvaluationPlan) == 0
    assert _count(session_factory, PersistedPlanExecution) == 0
