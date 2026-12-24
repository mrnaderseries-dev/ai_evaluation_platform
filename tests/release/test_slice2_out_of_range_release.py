from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.domain import EvaluationMeasurement, EvaluationStatus
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    EvaluationPlanExecutor,
    default_evaluators,
)
from ai_eval_platform.release import ReleaseEvaluationService
from ai_eval_platform.release.service import _measurement_is_usable
from ai_eval_platform.storage.models import PolicyDecision

from tests.release.conftest import build_plan, with_declared_retrieval_sources

ANSWERS = {f"What is {n} + {n}?": str(2 * n) for n in range(2, 12)}


class _Invoker:
    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        return AgentAnswer(
            content=ANSWERS.get(question, "unknown"),
            latency_ms=120,
            model_name="stub-model",
            context_resources=("doc-1", "doc-2"),
            context_contents=("The answer is 4.", "The answer is 6."),
            citations=("doc-1",),
        )


class _ScriptedGroundedness:
    metric_name = "groundedness"

    def __init__(self, script):
        self._script = script

    def evaluate(self, target):
        kind = self._script.get(target.context.input, "ok")
        if kind == "out_of_range":
            return EvaluationMeasurement(metric_name=self.metric_name, status=EvaluationStatus.SUCCESS, value=1.5, score=1.5)
        if kind == "timeout":
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type="EngineTransportError",
                failure_kind=MeasurementFailureKind.TIMEOUT,
            )
        if kind == "missing":
            return EvaluationMeasurement(metric_name=self.metric_name, status=EvaluationStatus.UNAVAILABLE)
        if kind == "unknown":
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.ERROR,
                error_type="Weird",
                metadata={"failure_kind": "bogus-kind"},
            )
        return EvaluationMeasurement(metric_name=self.metric_name, status=EvaluationStatus.SUCCESS, value=0.8, score=0.8)


MIXED_SCRIPT = {
    "What is 2 + 2?": "out_of_range",
    "What is 3 + 3?": "timeout",
    "What is 4 + 4?": "missing",
    "What is 5 + 5?": "unknown",
}


def _run(session_factory, script, key):
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=EvaluationPlanExecutor(
            invoker=_Invoker(),
            evaluators=with_declared_retrieval_sources(default_evaluators() + (_ScriptedGroundedness(script),)),
        ),
    )
    result = service.run(build_plan(), idempotency_key=key)
    with session_factory() as session:
        (decision,) = session.scalars(select(PolicyDecision))
    return result, decision


def _finding(decision, rule_id):
    (finding,) = [f for f in decision.details["findings"] if f["rule_id"] == rule_id]
    return finding


def test_out_of_range_rows_are_counted_and_excluded_on_the_production_path(session_factory, seeded):
    result, decision = _run(session_factory, MIXED_SCRIPT, "slice2-mixed")

    measured = {item["metric_name"]: item for item in decision.details["metric_measurements"]}
    groundedness = measured["groundedness"]

    assert groundedness["total_rows"] == 10
    assert groundedness["out_of_range_rows"] == 1
    assert groundedness["successful_rows"] == 6
    assert groundedness["measured_rows"] == 6
    assert groundedness["mean_score"] == pytest.approx(0.8)
    assert groundedness["failure_kind_counts"] == {"missing": 1, "timeout": 1, "unknown": 1}
    assert list(groundedness["failure_kind_counts"]) == ["missing", "timeout", "unknown"]

    assert result.outcome == "inconclusive"
    assert result.rule_id == "measurement_out_of_range"
    assert decision.decision_semantics_version == "2.0.0"
    assert decision.details["rule_category"] == "measurement_trust"
    assert "measurement.in_range:groundedness" in decision.details["missing_requirements"]
    assert _finding(decision, "measurement_out_of_range")["status"] == "matched"


def test_an_out_of_range_row_does_not_cover_its_case(session_factory, seeded):
    _result, decision = _run(session_factory, {"What is 2 + 2?": "out_of_range"}, "slice2-coverage")

    coverage = _finding(decision, "case_measurement_coverage_insufficient")
    dataset = _finding(decision, "dataset_case_measurement_incomplete")

    assert coverage["status"] == "matched"
    assert coverage["observed"]["measured_cases"] == 9
    assert dataset["status"] == "matched"
    assert dataset["observed"]["ds-1.measured_cases"] == 9


def test_an_in_range_run_records_no_out_of_range_rows(session_factory, seeded):
    result, decision = _run(session_factory, {}, "slice2-clean")

    measured = {item["metric_name"]: item for item in decision.details["metric_measurements"]}

    assert measured["groundedness"]["out_of_range_rows"] == 0
    assert measured["groundedness"]["failure_kind_counts"] == {}
    assert _finding(decision, "measurement_out_of_range")["status"] == "not_matched"
    assert result.rule_id != "measurement_out_of_range"


def _row(score, status="success", **metrics):
    return SimpleNamespace(score=score, metrics={"status": status, "value": score, **metrics})


@pytest.mark.parametrize(
    ("metric", "score", "usable"),
    [
        ("semantic_similarity", -0.5, True),
        ("semantic_similarity", -1.5, False),
        ("groundedness", 1.5, False),
        ("groundedness", 0.5, True),
        ("groundedness", float("nan"), False),
    ],
)
def test_usability_applies_declared_bounds(metric, score, usable):
    assert _measurement_is_usable(_row(score), metric) is usable


def test_latency_has_no_upper_bound_and_stays_usable():
    row = SimpleNamespace(score=None, metrics={"status": "success", "value": 900000.0})

    assert _measurement_is_usable(row, "latency") is True
