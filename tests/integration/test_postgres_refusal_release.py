from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from ai_eval_platform.evaluation.domain import EvaluationStatus, measurement_status
from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.policy.rule_catalog import PolicyOutcome
from tests.integration.postgres_support import SessionFactory, fresh_database, requires_postgres
from tests.release.conftest import CANDIDATE_VERSION
from tests.release.semantics4_support import release, seed
from tests.release.test_refusal_release import (
    REFUSED_INDEX,
    SEMANTICS,
    _refused_results,
    _service,
)

pytestmark = requires_postgres


@pytest.fixture()
def postgres_sessions():
    with fresh_database("ai_eval_refusal") as url:
        engine = create_engine(url, future=True)
        MigrationRunner(engine).upgrade()
        engine.dispose()
        factory = SessionFactory(url)
        try:
            yield factory
        finally:
            factory.dispose()


@pytest.mark.parametrize(
    ("rules", "plan_builder", "version"), SEMANTICS, ids=[s[2] for s in SEMANTICS]
)
def test_on_postgres_a_refusal_matching_the_answer_never_allows_a_release(
    postgres_sessions, rules, plan_builder, version
):
    seed(postgres_sessions)
    release_service = _service(
        postgres_sessions, rules(), {(CANDIDATE_VERSION, REFUSED_INDEX)}
    )

    _bundle, decision = release(release_service, plan_builder(), f"pg-refused-{version}")

    assert decision.decision_semantics_version == version
    assert decision.outcome is not PolicyOutcome.ALLOWED

    refused = _refused_results(postgres_sessions)
    assert refused
    assert not [row for row in refused if row.passed is True]
    assert not [
        row
        for row in refused
        if row.passed is None
        and (
            row.score is not None
            or measurement_status(row.metrics) is not EvaluationStatus.UNAVAILABLE
        )
    ]
