from __future__ import annotations

import pytest

from ai_eval_platform.release import ReleaseEvaluationService, ReleasePersistenceError
from ai_eval_platform.release.domain import plan_content_hash
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import PersistedEvaluationPlan

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    build_plan,
    engine,
    seeded,
    session_factory,
)


def test_a_legacy_plan_hash_still_reads_but_cannot_be_re_persisted(
    session_factory, seeded
):
    plan = build_plan()
    requirements = tuple(
        requirement.model_copy(
            update={"required_capabilities": frozenset({"retrieval", "grounding"})}
        )
        if requirement.requirement_id == "agentic_rag.groundedness"
        else requirement
        for requirement in plan.requirements
    )
    legacy_plan = plan.model_copy(update={"requirements": requirements})
    legacy_payload = legacy_plan.model_dump(mode="json")

    for requirement in legacy_payload["requirements"]:
        if requirement["requirement_id"] == "agentic_rag.groundedness":
            requirement["required_capabilities"] = ["retrieval", "grounding"]

    legacy_hash = plan_content_hash(legacy_payload)
    assert legacy_hash != plan_content_hash(legacy_plan.model_dump(mode="json"))

    with session_factory() as session:
        session.add(
            PersistedEvaluationPlan(
                plan_id=legacy_plan.plan_id,
                agent_id=legacy_plan.agent_id,
                agent_type=legacy_plan.agent_type,
                from_agent_version_id=legacy_plan.from_agent_version_id,
                to_agent_version_id=legacy_plan.to_agent_version_id,
                change_id="legacy-change",
                strategy_name=legacy_plan.strategy_name,
                strategy_version=legacy_plan.strategy_version,
                policy_version=legacy_plan.policy_version,
                content_hash=legacy_hash,
                plan_payload=legacy_payload,
            )
        )

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(),
    )

    assert service.get_plan(legacy_plan.plan_id) == legacy_plan

    with pytest.raises(
        ReleasePersistenceError, match="already exists with different content"
    ):
        service.persist_plan(legacy_plan)
