"""The plan-driven path for P0-1, end to end.

``tool_selection`` declares ``tool_usage`` as a release-critical metric. The
plan executor builds criteria from ``EvaluationCase.expected_answer`` only, so
no required/forbidden tools reach the evaluator. Before the fix that produced a
1.0 pass for zero calls and the chain reached ``allowed``. These tests run the
real planner, executor, matrix, barrier and release service.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.planning import (
    AgentDescriptor,
    ChangeDescription,
    ComponentChange,
    DatasetDescriptor,
    EvaluationPlanner,
)
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import (
    MULTI_STEP_TOOL_REQUIREMENT_METRICS,
    MultiStepToolAgentStrategy,
    StrategyRegistry,
)
from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.matrix import CompletionBarrierError
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PolicyDecision,
)

from tests.release.conftest import engine, session_factory  # noqa: F401

AGENT_ID = "tool-agent"
BASELINE_VERSION = "tool-v1"
CANDIDATE_VERSION = "tool-v2"
DATASET_ID = "tool-dataset"
DATASET_VERSION_ID = "tool-ds-1"

COVERED_REQUIREMENT_TYPES = frozenset(MULTI_STEP_TOOL_REQUIREMENT_METRICS)


@pytest.fixture()
def tool_selection_seeded(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Tool Agent"))
        session.add(
            AgentVersion(
                agent_version_id=BASELINE_VERSION,
                agent_id=AGENT_ID,
                version=BASELINE_VERSION,
            )
        )
        session.add(
            AgentVersion(
                agent_version_id=CANDIDATE_VERSION,
                agent_id=AGENT_ID,
                version=CANDIDATE_VERSION,
            )
        )
        session.add(Dataset(dataset_id=DATASET_ID, name="Tool Set"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=1,
            )
        )
        session.add(
            EvaluationCase(
                case_id="tool-case-1",
                dataset_version_id=DATASET_VERSION_ID,
                external_case_id="q1",
                question="Call the search tool",
                expected_answer="done",
            )
        )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)

    return True


def build_tool_selection_plan():
    planner = EvaluationPlanner(
        StrategyRegistry([MultiStepToolAgentStrategy()])
    )

    changes = ChangeDescription(
        change_id="tool-change",
        agent_id=AGENT_ID,
        from_agent_version_id=BASELINE_VERSION,
        to_agent_version_id=CANDIDATE_VERSION,
        changes=(
            ComponentChange(
                component="tool",
                change_type="tool",
                operation="modified",
                source="version_diff",
                before_fingerprint="before",
                after_fingerprint="after",
            ),
        ),
        completeness="complete",
    )

    dataset = DatasetDescriptor(
        dataset_version_id=DATASET_VERSION_ID,
        dataset_id=DATASET_ID,
        capabilities_covered=frozenset({"tool_use", "planning"}),
        requirement_types_covered=COVERED_REQUIREMENT_TYPES,
        quality_status="validated",
        validation_evidence_refs=("ev-tool",),
        is_active=True,
        metrics_covered=frozenset(
            metric
            for requirement_type in COVERED_REQUIREMENT_TYPES
            for metric in MULTI_STEP_TOOL_REQUIREMENT_METRICS.get(
                requirement_type, ()
            )
        ),
    )

    return planner.plan(
        PlanRequest(
            agent=AgentDescriptor(
                agent_id=AGENT_ID,
                agent_type="multi_step_tool_agent",
                capabilities=frozenset({"tool_use", "planning"}),
            ),
            changes=changes,
            datasets=[dataset],
        )
    )


def test_zero_tool_calls_with_missing_expectations_cannot_reach_allowed(
    session_factory, tool_selection_seeded
):
    plan = build_tool_selection_plan()

    assert any(
        requirement.requirement_type == "tool_selection"
        and "tool_usage" in requirement.required_metrics
        and requirement.required_for_release
        for requirement in plan.requirements
    )

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(
            answers={
                BASELINE_VERSION: {"q1": "done"},
                CANDIDATE_VERSION: {"q1": "done"},
            }
        ),
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(plan)

    unmet = excinfo.value.unmet_requirements
    assert (
        f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}"
        ".unmeasured:tool_usage"
    ) in unmet
    assert (
        f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"
        ".unmeasured:tool_usage"
    ) in unmet

    with session_factory() as session:
        assert list(session.scalars(select(PolicyDecision))) == []
