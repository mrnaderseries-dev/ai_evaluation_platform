"""An evaluation whose profile leaves WRITE tools uncontrolled is refused before the agent is called."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.evaluation.refusals import RefusalCode, refusal_code_of
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService, TriggerNotReady
from ai_eval_platform.policy.engine import PolicyRules
from ai_eval_platform.release.service import ReleaseEvaluationService, ReleaseExecutionError
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import (
    CoverageGapOccurrence,
    EvaluationRun,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    PolicyDecision,
    Run,
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.release.semantics4_support import evaluators
from tests.release.test_evaluation_refusal_gaps import NeverInvoked, _gaps
from tests.release.test_gaps_never_change_a_release import SEMANTICS, _measured, _release, second_factory
from tests.release.semantics4_support import Invoker

CODE = "WRITE_HANDLING_MISSING"
WRITE = {"name": "cancel_order", "effect": "WRITE"}
UNDECLARED = {"name": "refund_order"}
BOTH = (BASELINE_VERSION, CANDIDATE_VERSION)


def _profile(session_factory, version, *tools, number="1", **content):
    with session_factory() as session:
        AgentProfileRepository(session).create(version, AgentProfile(
            profile_version=number, visibility_level="V2", tools=list(tools), **content
        ))


def _trigger(session_factory, invoker=None):
    return ApiTriggerService(
        session_factory=session_factory, invoker=invoker or NeverInvoked(), evaluators=evaluators()
    )


def _count(session_factory, model):
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


@pytest.mark.parametrize("version", BOTH)
@pytest.mark.parametrize("tool", [WRITE, UNDECLARED], ids=["write", "undeclared"])
def test_the_trigger_refuses_before_a_plan_or_job_exists(session_factory, seeded, version, tool):
    _profile(session_factory, version, tool)
    with pytest.raises(TriggerNotReady) as raised:
        _trigger(session_factory).begin(build_plan())

    assert refusal_code_of(raised.value) is RefusalCode.WRITE_HANDLING_MISSING
    assert version in str(raised.value) and tool["name"] in str(raised.value)
    (gap,) = _gaps(session_factory)
    assert (gap.code, gap.stage, gap.agent_version_id) == (CODE, "trigger", CANDIDATE_VERSION)
    for model in (PersistedEvaluationPlan, PersistedPlanExecution, Run):
        assert _count(session_factory, model) == 0


@pytest.mark.parametrize("version", BOTH)
def test_a_profile_that_arrives_after_the_job_is_refused_by_the_worker(session_factory, seeded, version):
    service = _trigger(session_factory)
    start = service.begin(build_plan())
    _profile(session_factory, version, WRITE)
    worker = EvaluationWorker(session_factory=session_factory, service=service, retry_delay_seconds=0)
    reports = [worker.run_once() for _ in range(4)]

    assert [(r.retried, r.failed) for r in reports] == [(1, 0), (1, 0), (0, 1), (0, 0)]
    (gap,) = _gaps(session_factory)
    assert (gap.code, gap.stage, gap.source_key) == (CODE, "execution", start.execution_id)
    with session_factory() as session:
        row = session.get(PersistedPlanExecution, start.execution_id)
        assert (row.status, row.attempt_count) == ("failed", 3)
    for model in (Run, EvaluationRun, PolicyDecision):
        assert _count(session_factory, model) == 0


def test_a_direct_release_is_refused_too(session_factory, seeded):
    _profile(session_factory, CANDIDATE_VERSION, WRITE)
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(invoker=NeverInvoked(), evaluators=evaluators()),
        rules=PolicyRules(),
    )
    with pytest.raises(ReleaseExecutionError):
        service.run(build_plan(), idempotency_key="k")
    (gap,) = _gaps(session_factory)
    assert (gap.code, gap.stage) == (CODE, "execution")
    assert _count(session_factory, Run) == _count(session_factory, PolicyDecision) == 0


@pytest.mark.parametrize("handling", ["STAND_IN", "ISOLATED_COPY"])
def test_a_newer_profile_with_a_declaration_is_accepted(session_factory, seeded, handling):
    _profile(session_factory, CANDIDATE_VERSION, WRITE)
    _profile(session_factory, CANDIDATE_VERSION, WRITE, number="2", write_handling=handling)
    assert _trigger(session_factory).begin(build_plan()).execution_id
    assert _gaps(session_factory) == []


def test_a_newer_profile_without_a_declaration_is_refused(session_factory, seeded):
    _profile(session_factory, CANDIDATE_VERSION, WRITE, write_handling="STAND_IN")
    _profile(session_factory, CANDIDATE_VERSION, WRITE, number="2")
    with pytest.raises(TriggerNotReady):
        _trigger(session_factory).begin(build_plan())


@pytest.mark.parametrize("tools", [None, (), ({"name": "find_order", "effect": "READ"},)], ids=["none", "empty", "read"])
def test_without_a_named_write_tool_the_evaluation_starts_as_before(session_factory, seeded, tools):
    if tools is not None:
        _profile(session_factory, CANDIDATE_VERSION, *tools)
    assert _trigger(session_factory).begin(build_plan()).execution_id
    assert _gaps(session_factory) == []


@pytest.mark.parametrize(
    ("rules", "plan"), [pytest.param(*item.values[:2], id=item.id) for item in SEMANTICS]
)
def test_a_declared_write_tool_changes_no_metric_and_no_decision(session_factory, second_factory, rules, plan):
    class Declaring(Invoker):
        def __init__(self, factory):
            super().__init__()
            self.factory, self.first = factory, True

        def invoke(self, **kwargs):
            if self.first:
                self.first = False
                for version in BOTH:
                    _profile(self.factory, version, WRITE, write_handling="ISOLATED_COPY")
            return super().invoke(**kwargs)

    without = _release(session_factory, rules(), plan(), Invoker(), profile=False)
    declared = _release(second_factory, rules(), plan(), Declaring(second_factory), profile=False)
    assert declared == without
    assert _measured(second_factory) == _measured(session_factory)
