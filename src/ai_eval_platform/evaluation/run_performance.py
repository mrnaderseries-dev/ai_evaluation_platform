from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from numbers import Real
from typing import Any

import numpy as np

MEASURES = (
    "model_calls",
    "tool_calls",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "total_seconds",
    "model_seconds",
    "tool_seconds",
    "other_seconds",
)

_TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


@dataclass(frozen=True)
class RunPerformance:
    model_calls: int | None
    tool_calls: int | None
    input_tokens: float | None
    output_tokens: float | None
    total_tokens: float | None
    model_outputs_without_tokens: int
    total_seconds: float | None
    model_seconds: float | None
    tool_seconds: float | None
    other_seconds: float | None
    completed: bool = True


@dataclass(frozen=True)
class ExcludedCase:
    case_id: str
    reason: str


@dataclass(frozen=True)
class MeasureComparison:
    measure: str
    pair_count: int
    excluded: tuple[ExcludedCase, ...]
    old_median: float | None
    new_median: float | None
    median_ratio: float | None
    old_p95: float | None
    new_p95: float | None
    zero_old_cases: tuple[str, ...]


def _event_value(event: Any, name: str) -> Any:
    if isinstance(event, Mapping):
        return event.get(name)
    return getattr(event, name, None)


def _payload(event: Any) -> Mapping[str, Any]:
    payload = _event_value(event, "payload")
    return payload if isinstance(payload, Mapping) else {}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    number = float(value)
    if not isfinite(number) or number < 0:
        return None
    return number


def _token_counts(payload: Mapping[str, Any]) -> dict[str, float | None]:
    counts = {name: _number(payload.get(name)) for name in _TOKEN_FIELDS}
    input_tokens, output_tokens = counts["input_tokens"], counts["output_tokens"]

    if input_tokens is not None and output_tokens is not None:
        counts["total_tokens"] = input_tokens + output_tokens
    return counts


def _total_seconds(started_at: datetime | None, ended_at: datetime | None) -> float | None:
    if not isinstance(started_at, datetime) or not isinstance(ended_at, datetime):
        return None
    try:
        seconds = (ended_at - started_at).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(seconds) or seconds < 0:
        return None
    return float(seconds)


def measure_run(
    events: Iterable[Any],
    *,
    started_at: datetime | None,
    ended_at: datetime | None,
) -> RunPerformance:
    stored = list(events)
    total_seconds = _total_seconds(started_at, ended_at)
    completed = isinstance(ended_at, datetime) and not any(
        _event_value(event, "event_type") == "run_failed" for event in stored
    )
    if not stored:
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
            completed=completed,
        )

    model_calls = 0
    tool_calls = 0
    model_outputs_without_tokens = 0
    token_sums = {name: 0.0 for name in _TOKEN_FIELDS}
    token_unknown = {name: False for name in _TOKEN_FIELDS}
    model_latencies: list[float | None] = []
    tool_latencies: list[float | None] = []

    for event in stored:
        event_type = _event_value(event, "event_type")
        payload = _payload(event)
        if event_type == "model_output":
            model_calls += 1
            latencies = model_latencies
            has_tokens = True
            for name, value in _token_counts(payload).items():
                if value is None:
                    token_unknown[name] = True
                    has_tokens = False
                else:
                    token_sums[name] += value
            if not has_tokens:
                model_outputs_without_tokens += 1
            latencies.append(_number(payload.get("latency_ms")))
        elif event_type == "tool_completed":
            tool_calls += 1
            tool_latencies.append(_number(payload.get("latency_ms")))

    def token_sum(name: str) -> float | None:
        if token_unknown[name]:
            return None
        return token_sums[name]

    def latency_seconds(latencies: list[float | None]) -> float | None:
        if any(value is None for value in latencies):
            return None
        return sum(value for value in latencies if value is not None) / 1000.0

    has_model_output = model_calls > 0
    if has_model_output:
        reported_model_calls: int | None = model_calls
        input_tokens: float | None = token_sum("input_tokens")
        output_tokens: float | None = token_sum("output_tokens")
        total_tokens: float | None = token_sum("total_tokens")
        model_seconds: float | None = latency_seconds(model_latencies)
    else:
        reported_model_calls = None
        input_tokens = None
        output_tokens = None
        total_tokens = None
        model_seconds = None

    if tool_calls > 0:
        reported_tool_calls: int | None = tool_calls
        tool_seconds: float | None = latency_seconds(tool_latencies)
    elif has_model_output:
        reported_tool_calls = 0
        tool_seconds = 0.0
    else:
        reported_tool_calls = None
        tool_seconds = None

    other_seconds: float | None = None
    if (
        total_seconds is not None
        and model_seconds is not None
        and tool_seconds is not None
    ):
        remaining = total_seconds - model_seconds - tool_seconds
        if remaining >= 0:
            other_seconds = 0.0 if remaining == 0 else float(remaining)

    return RunPerformance(
        model_calls=reported_model_calls,
        tool_calls=reported_tool_calls,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        model_outputs_without_tokens=model_outputs_without_tokens,
        total_seconds=total_seconds,
        model_seconds=model_seconds,
        tool_seconds=tool_seconds,
        other_seconds=other_seconds,
        completed=completed,
    )


def _measure_value(run: RunPerformance | None, measure: str) -> float | None:
    if run is None:
        return None
    return _number(getattr(run, measure, None))


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return float(np.median(values))


def _p95(values: Sequence[float], pair_count: int) -> float | None:
    if pair_count < 20:
        return None
    return float(np.percentile(values, 95, method="linear"))


def compare_versions(
    old: Mapping[str, RunPerformance | None],
    new: Mapping[str, RunPerformance | None],
    measures: Sequence[str] = MEASURES,
) -> dict[str, MeasureComparison]:
    for measure in measures:
        if measure not in MEASURES:
            raise ValueError(f"unknown measure: {measure}")
    case_ids = sorted(set(old) | set(new))
    comparison: dict[str, MeasureComparison] = {}

    for measure in measures:
        excluded: list[ExcludedCase] = []
        old_values: list[float] = []
        new_values: list[float] = []
        ratios: list[float] = []
        zero_old_cases: list[str] = []
        pair_count = 0

        for case_id in case_ids:
            old_run = old.get(case_id)
            new_run = new.get(case_id)
            if old_run is None and new_run is None:
                excluded.append(ExcludedCase(case_id, "missing_in_both"))
                continue
            if old_run is None:
                excluded.append(ExcludedCase(case_id, "missing_in_old"))
                continue
            if new_run is None:
                excluded.append(ExcludedCase(case_id, "missing_in_new"))
                continue
            if not old_run.completed and not new_run.completed:
                excluded.append(ExcludedCase(case_id, "unfinished_in_both"))
                continue
            if not old_run.completed:
                excluded.append(ExcludedCase(case_id, "unfinished_in_old"))
                continue
            if not new_run.completed:
                excluded.append(ExcludedCase(case_id, "unfinished_in_new"))
                continue
            old_value = _measure_value(old_run, measure)
            new_value = _measure_value(new_run, measure)
            if old_value is None and new_value is None:
                excluded.append(ExcludedCase(case_id, "unknown_in_both"))
                continue
            if old_value is None:
                excluded.append(ExcludedCase(case_id, "unknown_in_old"))
                continue
            if new_value is None:
                excluded.append(ExcludedCase(case_id, "unknown_in_new"))
                continue
            pair_count += 1
            old_values.append(old_value)
            new_values.append(new_value)
            if old_value == 0:
                zero_old_cases.append(case_id)
            else:
                ratios.append(new_value / old_value)

        comparison[measure] = MeasureComparison(
            measure=measure,
            pair_count=pair_count,
            excluded=tuple(excluded),
            old_median=_median(old_values),
            new_median=_median(new_values),
            median_ratio=_median(ratios),
            old_p95=_p95(old_values, pair_count),
            new_p95=_p95(new_values, pair_count),
            zero_old_cases=tuple(zero_old_cases),
        )

    return comparison


__all__ = [
    "ExcludedCase",
    "MEASURES",
    "MeasureComparison",
    "RunPerformance",
    "compare_versions",
    "measure_run",
]
