from __future__ import annotations

from ai_eval_platform.evaluation.service import _summarize
from ai_eval_platform.storage.models import EvaluationResult


def _result(
    case_id: str,
    *,
    passed: bool | None,
    score: float | None,
    metrics: dict,
    metric_name: str = "quality",
    index: int = 1,
) -> EvaluationResult:
    return EvaluationResult(
        evaluation_result_id=f"{case_id}-{metric_name}-{index}",
        evaluation_run_id="erun-1",
        case_id=case_id,
        run_id="run-1",
        metric_name=metric_name,
        passed=passed,
        score=score,
        metrics=metrics,
    )


def test_mixed_statuses_only_count_success_for_pass_fail_and_mean():
    results = [
        _result(
            "case-1",
            passed=True,
            score=1.0,
            metrics={"status": "success"},
            index=1,
        ),
        _result(
            "case-2",
            passed=False,
            score=0.0,
            metrics={"status": "success"},
            index=2,
        ),
        _result(
            "case-3",
            passed=False,
            score=0.99,
            metrics={"status": "error"},
            index=3,
        ),
        _result(
            "case-4",
            passed=True,
            score=0.98,
            metrics={"status": "unavailable"},
            index=4,
        ),
        _result(
            "case-5",
            passed=False,
            score=0.97,
            metrics={},
            index=5,
        ),
        _result(
            "case-6",
            passed=True,
            score=0.96,
            metrics={"status": "unknown"},
            index=6,
        ),
    ]

    summary = _summarize(results)

    assert summary.total_cases == 6
    assert summary.passed_cases == 1
    assert summary.failed_cases == 1
    assert summary.unmeasured_cases == 4
    assert summary.no_verdict_cases == 0
    assert summary.metrics["result_count"] == 6
    assert summary.metrics["case_counts"] == {
        "passed": 1,
        "failed": 1,
        "unmeasured": 4,
        "no_verdict": 0,
    }
    assert summary.metrics["status_counts"] == {
        "success": 2,
        "unavailable": 1,
        "error": 1,
    }

    metric = summary.metrics["metric_summaries"]["quality"]

    assert metric["count"] == 6
    assert metric["passed"] == 1
    assert metric["failed"] == 1
    assert metric["unmeasured"] == 4
    assert metric["no_verdict"] == 0
    assert metric["mean_score"] == 0.5
    assert (
        metric["passed"]
        + metric["failed"]
        + metric["unmeasured"]
        + metric["no_verdict"]
        == metric["count"]
    )


def test_non_success_never_counts_as_passed_or_failed():
    results = [
        _result(
            "case-1",
            passed=False,
            score=0.4,
            metrics={"status": "error"},
            index=1,
        ),
        _result(
            "case-2",
            passed=True,
            score=0.8,
            metrics={"status": "unavailable"},
            index=2,
        ),
        _result(
            "case-3",
            passed=False,
            score=0.6,
            metrics={},
            index=3,
        ),
    ]

    summary = _summarize(results)

    assert summary.passed_cases == 0
    assert summary.failed_cases == 0
    assert summary.unmeasured_cases == 3
    assert summary.metrics["metric_summaries"]["quality"] == {
        "count": 3,
        "passed": 0,
        "failed": 0,
        "unmeasured": 3,
        "no_verdict": 0,
        "mean_score": None,
    }


def test_case_with_success_and_error_is_not_double_counted():
    results = [
        _result(
            "case-1",
            passed=True,
            score=1.0,
            metrics={"status": "success"},
            metric_name="quality",
            index=1,
        ),
        _result(
            "case-1",
            passed=False,
            score=0.0,
            metrics={"status": "error"},
            metric_name="latency",
            index=1,
        ),
        _result(
            "case-2",
            passed=False,
            score=0.0,
            metrics={"status": "success"},
            metric_name="quality",
            index=2,
        ),
        _result(
            "case-2",
            passed=False,
            score=0.0,
            metrics={"status": "error"},
            metric_name="latency",
            index=2,
        ),
    ]

    summary = _summarize(results)

    assert summary.total_cases == 2
    assert summary.passed_cases == 0
    assert summary.failed_cases == 1
    assert summary.unmeasured_cases == 1
    assert summary.no_verdict_cases == 0
    assert (
        summary.passed_cases
        + summary.failed_cases
        + summary.unmeasured_cases
        + summary.no_verdict_cases
        == summary.total_cases
    )
