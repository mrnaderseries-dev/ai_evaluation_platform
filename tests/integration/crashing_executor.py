from __future__ import annotations

import os
import sys
import time

from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    EvaluationPlanExecutor,
    default_evaluators,
)
from ai_eval_platform.planning import AgentDescriptor, EvaluationPlanner
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import AgenticRAGStrategy, StrategyRegistry

from tests.evaluation.test_plan_executor import (
    AGENT_ID,
    StubEvaluator,
    _dataset_descriptor,
    declared_metrics,
)
from tests.integration.postgres_support import SessionFactory
from tests.release.conftest import build_changes

URL_VARIABLE = "P3A_CRASH_DATABASE_URL"
READY_LINE = "AGENT CALLED"


class HangingInvoker:
    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        print(READY_LINE, flush=True)
        time.sleep(600)
        return AgentAnswer(content="never returned")


def build_plan():
    return EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()])).plan(
        PlanRequest(
            agent=AgentDescriptor(
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                capabilities=frozenset({"retrieval", "grounding"}),
            ),
            changes=build_changes(),
            datasets=[_dataset_descriptor()],
        )
    )


def main(execution_id: str) -> None:
    plan = build_plan()
    configured = {evaluator.metric_name for evaluator in default_evaluators()}
    extra = tuple(
        StubEvaluator(metric)
        for metric in sorted(declared_metrics(plan) - configured)
    )
    EvaluationPlanExecutor(
        invoker=HangingInvoker(),
        evaluators=default_evaluators() + extra,
    ).execute(
        plan=plan,
        execution_id=execution_id,
        session_factory=SessionFactory(os.environ[URL_VARIABLE]),
    )


if __name__ == "__main__":
    main(sys.argv[1])
