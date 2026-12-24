"""Task 1.3 — the barrier enforces the metrics a plan declared.

Three distinct states must not be confused:

* **declared and measured** — the metric has a persisted result that really
  measured something; the barrier is satisfied;
* **declared and missing** — no result row carries the metric name at all,
  usually because no evaluator for it was configured;
* **declared and unmeasured** — rows exist, but every one of them is
  ``unavailable``/``error``: the evaluator was asked and established nothing.

The last two both block. Before this, only "no rows at all" was caught, and
even that only as a component-level ``.results`` reason, so a plan could be
satisfied by metrics it never asked for.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.domain import (
    EvaluationMeasurement,
    EvaluationStatus,
)
from ai_eval_platform.evaluation.plan_executor import default_evaluators
from ai_eval_platform.release import (
    CompletionBarrierError,
    ReleaseEvaluationService,
)
from ai_eval_platform.release.fixture import (
    FIXTURE_CONTEXT_ITEMS,
    FixtureAgentExecutor,
)
from ai_eval_platform.storage.models import (
    EvaluationResult,
    PersistedEvidenceBundle,
    PolicyDecision,
)

from tests.release.conftest import (
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
    build_plan,
)
from tests.release.test_release_slice import correct_answers

CANDIDATE_COMPONENT = f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"
BASELINE_COMPONENT = f"evaluation:{BASELINE_VERSION}:{DATASET_VERSION_ID}"


class _FixedMetric:
    """An evaluator that always reports the same status for its metric."""

    def __init__(self, metric_name: str, status: EvaluationStatus) -> None:
        self.metric_name = metric_name
        self._status = status

    def evaluate(self, target):
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=self._status,
            score=1.0 if self._status is EvaluationStatus.SUCCESS else None,
            feedback=f"fixed {self._status.value}",
        )


def _evaluators_without(metric: str):
    return tuple(
        evaluator
        for evaluator in default_evaluators()
        if evaluator.metric_name != metric
    )


def _service(
    session_factory,
    *,
    evaluators,
    metrics=None,
    expected_context_sources=FIXTURE_CONTEXT_ITEMS,
):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(
            answers=correct_answers(),
            metrics=metrics,
            evaluators=evaluators,
            expected_context_sources=expected_context_sources,
        ),
    )


def _count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _declared_metrics(plan) -> set[str]:
    return {
        metric
        for requirement in plan.requirements
        if requirement.required_for_release
        for metric in requirement.required_metrics
    }


def test_declared_metrics_are_really_measured_on_the_happy_path(
    session_factory, seeded
):
    plan = build_plan()
    service = _service(
        session_factory,
        evaluators=(*_evaluators_without("groundedness"), _FixedMetric(
            "groundedness", EvaluationStatus.SUCCESS
        )),
    )

    result = service.run(plan, idempotency_key="metric-ok")

    declared = _declared_metrics(plan)
    assert {"retrieval", "latency", "exact_match"} <= declared

    with session_factory() as session:
        rows = list(session.scalars(select(EvaluationResult)))
        measured = {
            row.metric_name
            for row in rows
            if (row.metrics or {}).get("status") == "success"
        }
        retrieval_rows = [
            row for row in rows if row.metric_name == "retrieval"
        ]

    assert declared <= measured
    assert retrieval_rows
    assert {row.score for row in retrieval_rows} == {1.0}
    assert all(
        (row.metrics or {}).get("expected_sources_available") is True
        for row in retrieval_rows
    )
    assert service.decide(result.bundle_id).outcome == "allowed"


def test_count_only_retrieval_cannot_reach_allowed(session_factory, seeded):
    plan = build_plan()
    service = _service(
        session_factory,
        evaluators=(
            *_evaluators_without("groundedness"),
            _FixedMetric("groundedness", EvaluationStatus.SUCCESS),
        ),
        expected_context_sources=(),
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(plan, idempotency_key="metric-count-only")

    unmet = excinfo.value.unmet_requirements
    assert f"{CANDIDATE_COMPONENT}.unmeasured:retrieval" in unmet
    assert f"{BASELINE_COMPONENT}.unmeasured:retrieval" in unmet

    with session_factory() as session:
        retrieval_rows = [
            row
            for row in session.scalars(select(EvaluationResult))
            if row.metric_name == "retrieval"
        ]

    assert retrieval_rows
    assert {
        (row.metrics or {}).get("status") for row in retrieval_rows
    } == {"unavailable"}
    assert all(row.score is None for row in retrieval_rows)
    assert _count(session_factory, PersistedEvidenceBundle) == 0
    assert _count(session_factory, PolicyDecision) == 0


def test_a_missing_required_metric_blocks_the_decision(session_factory, seeded):
    """``retrieval`` is declared, but no evaluator for it is configured."""
    plan = build_plan()
    service = _service(
        session_factory,
        evaluators=(
            *_evaluators_without("retrieval"),
            _FixedMetric("groundedness", EvaluationStatus.SUCCESS),
        ),
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(plan, idempotency_key="metric-missing")

    unmet = excinfo.value.unmet_requirements
    assert f"{CANDIDATE_COMPONENT}.metric:retrieval" in unmet
    assert f"{BASELINE_COMPONENT}.metric:retrieval" in unmet
    # Nothing downstream of the barrier may exist.
    assert _count(session_factory, PersistedEvidenceBundle) == 0
    assert _count(session_factory, PolicyDecision) == 0


def test_a_required_metric_that_measured_nothing_blocks_the_decision(
    session_factory, seeded
):
    """Rows exist for ``retrieval``, but every one of them is ``unavailable``."""
    plan = build_plan()
    service = _service(
        session_factory,
        evaluators=(
            *_evaluators_without("retrieval"),
            _FixedMetric("retrieval", EvaluationStatus.UNAVAILABLE),
            _FixedMetric("groundedness", EvaluationStatus.SUCCESS),
        ),
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(plan, idempotency_key="metric-unmeasured")

    unmet = excinfo.value.unmet_requirements
    assert f"{CANDIDATE_COMPONENT}.unmeasured:retrieval" in unmet
    assert f"{BASELINE_COMPONENT}.unmeasured:retrieval" in unmet
    # The rows are present — this is not the "no result at all" case.
    with session_factory() as session:
        statuses = {
            (row.metrics or {}).get("status")
            for row in session.scalars(select(EvaluationResult))
            if row.metric_name == "retrieval"
        }

    assert statuses == {"unavailable"}
    assert _count(session_factory, PersistedEvidenceBundle) == 0
    assert _count(session_factory, PolicyDecision) == 0


def test_an_erroring_required_metric_blocks_the_decision(session_factory, seeded):
    plan = build_plan()
    service = _service(
        session_factory,
        evaluators=(
            *_evaluators_without("retrieval"),
            _FixedMetric("retrieval", EvaluationStatus.ERROR),
            _FixedMetric("groundedness", EvaluationStatus.SUCCESS),
        ),
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(plan, idempotency_key="metric-error")

    assert (
        f"{CANDIDATE_COMPONENT}.unmeasured:retrieval"
        in excinfo.value.unmet_requirements
    )


def test_an_undeclared_metric_does_not_satisfy_a_requirement(
    session_factory, seeded
):
    """Producing *some* metric is not the same as producing the declared one.

    ``exact_match`` is measured and passes, yet the plan also requires
    ``retrieval``; the barrier must not accept the component on the strength of
    the metrics it happened to get.
    """
    plan = build_plan()
    service = _service(
        session_factory,
        metrics=("exact_match",),
        evaluators=(
            *_evaluators_without("retrieval"),
            _FixedMetric("groundedness", EvaluationStatus.SUCCESS),
        ),
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        service.run(plan, idempotency_key="metric-partial")

    assert (
        f"{CANDIDATE_COMPONENT}.metric:retrieval"
        in excinfo.value.unmet_requirements
    )
