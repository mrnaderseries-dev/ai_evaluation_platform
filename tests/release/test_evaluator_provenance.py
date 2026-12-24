from __future__ import annotations

from sqlalchemy import select

from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import EvaluationRun

from tests.release.conftest import build_plan


def test_fixture_executor_records_bumped_evaluator_version(
    session_factory,
    seeded,
):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(),
    )

    service.run(build_plan(), idempotency_key="evaluator-version")

    with session_factory() as session:
        versions = {
            row.evaluator_version
            for row in session.scalars(select(EvaluationRun))
        }

    assert versions == {"fixture-1.1"}
