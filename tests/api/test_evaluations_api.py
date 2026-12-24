"""The operator read API answers "why was this release blocked?".

The data is real: a release service run produces the execution, the persisted
comparison and the policy decision, and the API is then asked to explain it.
Nothing in these tests stubs the storage layer.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.api.evaluations import _session
from ai_eval_platform.api.main import app
from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import PolicyDecision

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    build_plan,
    engine,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers
from tests.release.test_statistical_regression_gate import ComparingExecutor


@pytest.fixture()
def client(engine):
    def _override():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[_session] = _override

    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(_session, None)


def _run_regressed(session_factory) -> tuple[str, str]:
    """Execute a plan whose comparison records a groundedness regression."""
    plan = build_plan()
    executor = ComparingExecutor(answers=correct_answers())
    service = ReleaseEvaluationService(
        session_factory=session_factory, executor=executor
    )

    result = service.run(plan, idempotency_key="api-regression")

    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))

    return result.execution_id, decision.policy_decision_id


def test_comparisons_are_readable_for_an_execution(client, session_factory, seeded):
    execution_id, _ = _run_regressed(session_factory)

    response = client.get(f"/evaluations/{execution_id}/comparisons")

    assert response.status_code == 200
    (comparison,) = response.json()

    assert comparison["regressed_metrics"] == ["groundedness"]
    assert comparison["alpha"] == pytest.approx(0.05)
    assert comparison["baseline_agent_version_id"] != (
        comparison["candidate_agent_version_id"]
    )

    (metric,) = comparison["metrics"]
    assert metric["metric_name"] == "groundedness"
    assert metric["status"] == "regressed"
    assert metric["adjusted_p_value"] == pytest.approx(0.004)
    assert metric["decision_p_value"] == pytest.approx(0.004)
    assert metric["statistically_significant"] is True
    assert metric["baseline_median"] == pytest.approx(0.9)
    assert metric["candidate_median"] == pytest.approx(0.5)


def test_regressions_match_what_the_policy_used(client, session_factory, seeded):
    execution_id, decision_id = _run_regressed(session_factory)

    regressions = client.get(
        f"/evaluations/{execution_id}/regressions"
    ).json()

    (regression,) = regressions
    assert regression["metric_name"] == "groundedness"
    assert regression["rule_id"] == "statistical_metric_regression"
    assert regression["adjusted_p_value"] == pytest.approx(0.004)
    assert regression["alpha"] == pytest.approx(0.05)
    assert regression["baseline_evaluation_run_id"]
    assert regression["candidate_evaluation_run_id"]

    decision = client.get(f"/decisions/{decision_id}").json()

    # The regression the API shows is the one the decision recorded, from the
    # same differential analysis — the two readers cannot drift apart.
    assert decision["comparison_regressions"][0]["differential_analysis_id"] == (
        regression["differential_analysis_id"]
    )


def test_decisions_explain_the_blocked_release(client, session_factory, seeded):
    execution_id, decision_id = _run_regressed(session_factory)

    response = client.get(f"/evaluations/{execution_id}/decisions")

    assert response.status_code == 200
    (decision,) = response.json()

    assert decision["decision_id"] == decision_id
    assert decision["outcome"] == "blocked"
    assert decision["decision_semantics_version"] == "2.0.0"
    assert decision["rule_category"] == "regression_gate"
    assert decision["rule_id"] == "statistical_metric_regression"
    assert decision["missing_requirements"] == [
        "metric.regression:groundedness"
    ]
    assert decision["reasons"]
    assert "groundedness" in decision["reasons"][0]
    assert decision["policy_version"]
    assert decision["policy_content_hash"]
    assert decision["evidence_bundle_content_hash"]
    assert decision["human_review_required"] is False
    assert decision["comparison_regressions"]
    assert decision["block_on_statistical_regression"] is True


def test_an_unknown_execution_is_a_404_not_an_empty_list(client):
    for path in (
        "/evaluations/does-not-exist/comparisons",
        "/evaluations/does-not-exist/regressions",
        "/evaluations/does-not-exist/decisions",
    ):
        response = client.get(path)
        assert response.status_code == 404, path


def test_an_unknown_decision_is_a_404(client):
    assert client.get("/decisions/does-not-exist").status_code == 404


def test_an_execution_without_a_comparison_reports_none(client, session_factory, seeded):
    """No comparison is an empty view, never a fabricated "no difference"."""
    plan = build_plan()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
    )

    result = service.run(plan, idempotency_key="api-no-comparison")

    assert (
        client.get(f"/evaluations/{result.execution_id}/comparisons").json() == []
    )
    assert (
        client.get(f"/evaluations/{result.execution_id}/regressions").json() == []
    )

    (decision,) = client.get(
        f"/evaluations/{result.execution_id}/decisions"
    ).json()

    assert decision["rule_id"] != "statistical_metric_regression"
    assert decision["comparison_regressions"] == []


def test_decision_pagination_is_bounded(client, session_factory, seeded):
    execution_id, _ = _run_regressed(session_factory)

    assert client.get(
        f"/evaluations/{execution_id}/decisions?limit=0"
    ).status_code == 422
    assert client.get(
        f"/evaluations/{execution_id}/decisions?limit=10000"
    ).status_code == 422
