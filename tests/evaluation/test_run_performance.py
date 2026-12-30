from __future__ import annotations

from dataclasses import fields
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ai_eval_platform.evaluation.run_performance import RunPerformance, compare_versions, measure_run

START = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def at(seconds):
    return START + timedelta(seconds=seconds)


def event(event_type, **payload):
    return SimpleNamespace(event_type=event_type, payload=payload)


def model(input_tokens=10, output_tokens=5, total_tokens=15, latency_ms=1000):
    payload = {}
    if input_tokens is not None:
        payload["input_tokens"] = input_tokens
    if output_tokens is not None:
        payload["output_tokens"] = output_tokens
    if total_tokens is not None:
        payload["total_tokens"] = total_tokens
    if latency_ms is not None:
        payload["latency_ms"] = latency_ms
    return event("model_output", **payload)


def tool(latency_ms=1000):
    payload = {}
    if latency_ms is not None:
        payload["latency_ms"] = latency_ms
    return event("tool_completed", **payload)


def perf(total_seconds):
    return RunPerformance(
        model_calls=None,
        tool_calls=None,
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        model_outputs_without_tokens=0,
        total_seconds=total_seconds,
        model_seconds=None,
        tool_seconds=None,
        other_seconds=None,
    )


def test_measure_run_counts_calls_tokens_and_time():
    events = [
        model(10, 5, 15, 3000),
        model(10, 5, 15, 4000),
        tool(2500),
        tool(1500),
        tool(500),
    ]

    result = measure_run(events, started_at=at(0), ended_at=at(12))

    assert result.model_calls == 2
    assert result.tool_calls == 3
    assert result.input_tokens == 20
    assert result.output_tokens == 10
    assert result.total_tokens == 30
    assert result.model_outputs_without_tokens == 0
    assert result.total_seconds == 12.0
    assert result.model_seconds == 7.0
    assert result.tool_seconds == 4.5
    assert result.other_seconds == 0.5


def test_measure_run_leaves_other_time_unknown_when_calls_overlap():
    events = [model(1, 1, 2, 6000), tool(6000)]

    result = measure_run(events, started_at=at(0), ended_at=at(10))

    assert result.model_calls == 1
    assert result.tool_calls == 1
    assert result.total_seconds == 10.0
    assert result.model_seconds == 6.0
    assert result.tool_seconds == 6.0
    assert result.other_seconds is None


def test_measure_run_reports_unknown_token_sum_and_the_events_without_tokens():
    events = [model(10, 5, 15, 1000), model(None, None, None, 1000)]

    result = measure_run(events, started_at=at(0), ended_at=at(5))

    assert result.model_calls == 2
    assert result.tool_calls == 0
    assert result.input_tokens is None
    assert result.output_tokens is None
    assert result.total_tokens is None
    assert result.model_outputs_without_tokens == 1
    assert result.total_seconds == 5.0
    assert result.model_seconds == 2.0
    assert result.tool_seconds == 0.0
    assert result.other_seconds == 3.0


def test_measure_run_reports_unknown_latency_sums_when_one_call_lacks_latency():
    events = [model(1, 1, 2, 1000), model(1, 1, 2, None), tool(500), tool(None)]

    result = measure_run(events, started_at=at(0), ended_at=at(5))

    assert result.model_calls == 2
    assert result.tool_calls == 2
    assert result.input_tokens == 2
    assert result.output_tokens == 2
    assert result.total_tokens == 4
    assert result.model_outputs_without_tokens == 0
    assert result.total_seconds == 5.0
    assert result.model_seconds is None
    assert result.tool_seconds is None
    assert result.other_seconds is None


def test_measure_run_without_events_reports_unknown_counts_and_event_measures():
    result = measure_run([], started_at=at(0), ended_at=at(10))

    assert result.model_calls is None
    assert result.tool_calls is None
    assert result.input_tokens is None
    assert result.output_tokens is None
    assert result.total_tokens is None
    assert result.model_outputs_without_tokens == 0
    assert result.total_seconds == 10.0
    assert result.model_seconds is None
    assert result.tool_seconds is None
    assert result.other_seconds is None


def test_measure_run_with_only_lifecycle_and_answer_events_reports_unknown_model_and_tool_measures():
    events = [
        event("run_started"),
        event("answer_generated"),
        event("run_completed"),
    ]

    result = measure_run(events, started_at=at(0), ended_at=at(5))

    assert result.model_calls is None
    assert result.tool_calls is None
    assert result.input_tokens is None
    assert result.output_tokens is None
    assert result.total_tokens is None
    assert result.model_outputs_without_tokens == 0
    assert result.total_seconds == 5.0
    assert result.model_seconds is None
    assert result.tool_seconds is None
    assert result.other_seconds is None


def test_compare_versions_excludes_a_run_without_model_output_as_unknown_in_new():
    old = {"c": measure_run([model(10, 5, 15, 1000)], started_at=at(0), ended_at=at(5))}
    new = {
        "c": measure_run(
            [
                event("run_started"),
                event("answer_generated"),
                event("run_completed"),
            ],
            started_at=at(0),
            ended_at=at(5),
        )
    }

    result = compare_versions(old, new, measures=("model_calls",))["model_calls"]

    assert result.pair_count == 0
    assert [(item.case_id, item.reason) for item in result.excluded] == [
        ("c", "unknown_in_new")
    ]
    assert result.old_median is None
    assert result.new_median is None
    assert result.median_ratio is None
    assert result.old_p95 is None
    assert result.new_p95 is None
    assert result.zero_old_cases == ()


def test_compare_versions_reports_pairs_exclusions_medians_ratio_and_percentiles():
    old = {
        "a": perf(10.0),
        "b": perf(20.0),
        "zero": perf(0.0),
        "only_old": perf(5.0),
        "unknown_old": perf(None),
        "unknown_new": perf(5.0),
    }
    new = {
        "a": perf(20.0),
        "b": perf(30.0),
        "zero": perf(10.0),
        "only_new": perf(5.0),
        "unknown_new": perf(None),
        "unknown_old": perf(5.0),
    }

    result = compare_versions(old, new, measures=("total_seconds",))["total_seconds"]

    assert result.pair_count == 3
    assert [(item.case_id, item.reason) for item in result.excluded] == [
        ("only_new", "missing_in_old"),
        ("only_old", "missing_in_new"),
        ("unknown_new", "unknown_in_new"),
        ("unknown_old", "unknown_in_old"),
    ]
    assert result.old_median == 10.0
    assert result.new_median == 20.0
    assert result.median_ratio == 1.75
    assert result.old_p95 is None
    assert result.new_p95 is None
    assert result.zero_old_cases == ("zero",)


@pytest.mark.parametrize(("tokens", "expected", "without"), [
    ((10, 5, None), 15, 0),
    ((10, 5, 99), 15, 0),
    ((0, 0, None), 0, 0),
    ((10, None, 40), 40, 1),
    ((None, 5, 40), 40, 1),
    ((None, None, 40), 40, 1),
    ((10, None, None), None, 1),
    ((None, 5, None), None, 1),
])
def test_the_platform_adds_the_tokens_and_uses_a_reported_total_only_when_a_part_is_missing(tokens, expected, without):
    result = measure_run([model(*tokens)], started_at=at(0), ended_at=at(5))

    assert result.total_tokens == expected
    assert result.model_outputs_without_tokens == without


def test_the_total_is_decided_for_each_model_output():
    both = measure_run([model(10, 5, 99), model(None, None, 40)], started_at=at(0), ended_at=at(5))
    one = measure_run([model(10, 5, 99), model(10, None, None)], started_at=at(0), ended_at=at(5))

    assert both.total_tokens == 55
    assert one.total_tokens is None


def run_of(seconds, *others, ended=True):
    return measure_run([model(), *others], started_at=at(0), ended_at=at(seconds) if ended else None)


@pytest.mark.parametrize("stopped", [run_of(1, event("run_failed", stop_reason="STEP_LIMIT")), run_of(1, ended=False)])
def test_an_unfinished_run_never_enters_a_pair(stopped):
    done = run_of(10, event("run_completed"))
    result = compare_versions(
        {"both": stopped, "done": done, "new": done, "old": stopped, "gone": stopped},
        {"both": stopped, "done": done, "new": stopped, "old": done, "gone": None},
    )

    assert stopped.completed is False and done.completed is True
    for item in result.values():
        assert item.pair_count == 1
        assert item.old_median == item.new_median
        assert [(case.case_id, case.reason) for case in item.excluded] == [
            ("both", "unfinished_in_both"), ("gone", "missing_in_new"),
            ("new", "unfinished_in_new"), ("old", "unfinished_in_old"),
        ]


def test_unfinished_is_the_reason_even_when_the_value_is_unknown_too():
    stopped = measure_run([event("run_failed")], started_at=at(0), ended_at=at(1))
    result = compare_versions({"c": run_of(5)}, {"c": stopped}, measures=("model_calls",))["model_calls"]

    assert [(case.case_id, case.reason) for case in result.excluded] == [("c", "unfinished_in_new")]


def test_compare_versions_reports_a_zero_old_value_as_an_unknown_ratio():
    result = compare_versions(
        {"c": perf(0.0)}, {"c": perf(4.0)}, measures=("total_seconds",)
    )["total_seconds"]

    assert result.pair_count == 1
    assert result.old_median == 0.0
    assert result.new_median == 4.0
    assert result.median_ratio is None
    assert result.zero_old_cases == ("c",)
    assert result.excluded == ()


def test_compare_versions_with_19_pairs_has_unknown_95th_percentiles():
    old = {f"c{i}": perf(float(i)) for i in range(1, 20)}
    new = {f"c{i}": perf(float(2 * i)) for i in range(1, 20)}

    result = compare_versions(old, new, measures=("total_seconds",))["total_seconds"]

    assert result.pair_count == 19
    assert result.old_median == 10.0
    assert result.new_median == 20.0
    assert result.median_ratio == 2.0
    assert result.old_p95 is None
    assert result.new_p95 is None
    assert result.excluded == ()
    assert result.zero_old_cases == ()


def test_compare_versions_with_20_pairs_has_95th_percentiles():
    old = {f"c{i}": perf(float(i)) for i in range(1, 21)}
    new = {f"c{i}": perf(float(2 * i)) for i in range(1, 21)}

    result = compare_versions(old, new, measures=("total_seconds",))["total_seconds"]

    assert result.pair_count == 20
    assert result.old_median == 10.5
    assert result.new_median == 21.0
    assert result.median_ratio == 2.0
    assert result.old_p95 == pytest.approx(19.05)
    assert result.new_p95 == pytest.approx(38.1)
    assert result.excluded == ()
    assert result.zero_old_cases == ()


def test_compare_versions_returns_every_measure_and_no_verdict():
    result = compare_versions({"c": perf(1.0)}, {"c": perf(2.0)})

    assert set(result) == {
        "model_calls",
        "tool_calls",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "total_seconds",
        "model_seconds",
        "tool_seconds",
        "other_seconds",
    }
    comparison = result["total_seconds"]
    names = {item.name for item in fields(comparison)}
    assert not {"verdict", "better", "worse", "significant", "score"} & names
    text = repr(comparison).lower()
    assert not any(word in text for word in ("better", "worse", "significant", "score"))
