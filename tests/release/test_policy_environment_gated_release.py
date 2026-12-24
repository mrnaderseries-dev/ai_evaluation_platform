from __future__ import annotations

import json

import pytest

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.policy.engine import rules_from_environment
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.service import ReleaseEvaluationService
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
)
from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_ID,
    DATASET_VERSION_ID,
    build_plan,
)

N_CASES = 100
FAILED_CASES = 20
WAIVED = ["citation", "groundedness", "retrieval"]
ENVIRONMENT = {
    "AI_EVAL_POLICY_VERSION": "3.0.0-env-release",
    "AI_EVAL_POLICY_METRIC_THRESHOLDS": "exact_match=0.75",
    "AI_EVAL_POLICY_UNGATED_METRICS": ",".join(WAIVED),
    "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE": "false",
    "AI_EVAL_POLICY_STATISTICAL_GATE": json.dumps(
        {
            "gating_metrics": ["exact_match"],
            "margins": {"exact_match": 0.05},
            "alpha": 0.05,
            "statistically_ungated_metrics": WAIVED,
        }
    ),
}


@pytest.fixture()
def seeded_100(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Agent One"))
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(AgentVersion(agent_version_id=version, agent_id=AGENT_ID, version=version))
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(DatasetVersion(dataset_version_id=DATASET_VERSION_ID, dataset_id=DATASET_ID, version="1", case_count=N_CASES))
        for index in range(1, N_CASES + 1):
            session.add(
                EvaluationCase(
                    case_id=f"case-{index:03d}",
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=f"q{index}",
                    question=f"What is {index} + {index}?",
                    expected_answer=str(2 * index),
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)
    return True


def test_a_gated_policy_configured_only_from_the_environment_reaches_allowed(session_factory, seeded_100):
    rules = rules_from_environment(ENVIRONMENT)
    wrong = {f"q{index}": "wrong" for index in range(1, FAILED_CASES + 1)}
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers={BASELINE_VERSION: dict(wrong), CANDIDATE_VERSION: dict(wrong)}),
        rules=rules,
    )
    plan = build_plan().model_copy(update={"policy_version": rules.policy_version})

    result = service.run(plan, idempotency_key="env-gated")

    assert result.outcome is PolicyOutcome.ALLOWED
    assert result.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert result.decision_semantics_version == "3.0.0"
