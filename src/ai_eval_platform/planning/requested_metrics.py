from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ai_eval_platform.evaluation.metrics import RESOLVABLE_METRIC_NAMES

from .domain import EvaluationRequirement, make_reason_ref

REQUESTED_METRICS_KEY = "requested_metrics"
ONLY_WHEN_LISTED = "exact_match"


def checked_metrics(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{REQUESTED_METRICS_KEY} must be a list of metric names")
    if not value:
        raise ValueError(
            f"{REQUESTED_METRICS_KEY} must name at least one metric; "
            "leave it out for the default metrics"
        )

    for position, name in enumerate(value, start=1):
        if not isinstance(name, str):
            raise ValueError(f"{REQUESTED_METRICS_KEY} entry {position} is not text")
        if not name.strip():
            raise ValueError(f"{REQUESTED_METRICS_KEY} entry {position} is empty")
        if name not in RESOLVABLE_METRIC_NAMES:
            raise ValueError(
                f"{REQUESTED_METRICS_KEY}: {name!r} is not a known metric; known are "
                + ", ".join(sorted(RESOLVABLE_METRIC_NAMES))
            )
        if name in value[: position - 1]:
            raise ValueError(f"{REQUESTED_METRICS_KEY} names {name!r} twice")

    return tuple(sorted(value))


def stored_metrics(config: Mapping[str, Any] | None) -> tuple[str, ...] | None:
    if not config or REQUESTED_METRICS_KEY not in config:
        return None
    return checked_metrics(config[REQUESTED_METRICS_KEY])


def agent_settings(config: Mapping[str, Any] | None) -> dict[str, Any]:
    return {
        name: value
        for name, value in (config or {}).items()
        if name != REQUESTED_METRICS_KEY
    }


def with_requested_metrics(
    requirements: Sequence[EvaluationRequirement],
    requested: tuple[str, ...] | None,
    *,
    agent_type: str,
    strategy_name: str,
) -> tuple[EvaluationRequirement, ...]:
    if requested is None:
        return tuple(requirements)

    kept: list[EvaluationRequirement] = []

    for item in requirements:
        if ONLY_WHEN_LISTED in requested or ONLY_WHEN_LISTED not in item.required_metrics:
            kept.append(item)
            continue

        others = tuple(name for name in item.required_metrics if name != ONLY_WHEN_LISTED)

        if others:
            kept.append(item.model_copy(update={"required_metrics": others}))

    required = {name for item in kept for name in item.required_metrics}
    kept.extend(
        EvaluationRequirement(
            requirement_id=f"{agent_type}.{name}",
            requirement_type=name,
            priority="medium",
            reason_refs=(make_reason_ref("baseline", strategy_name),),
            required_metrics=(name,),
        )
        for name in requested
        if name not in required
    )
    return tuple(kept)


def request_limitations(requested: tuple[str, ...] | None) -> tuple[str, ...]:
    if requested is None or ONLY_WHEN_LISTED in requested:
        return ()
    return (
        f"The agent version lists its metrics without {ONLY_WHEN_LISTED}, "
        f"so {ONLY_WHEN_LISTED} is not required.",
    )


__all__ = [
    "REQUESTED_METRICS_KEY",
    "agent_settings",
    "checked_metrics",
    "request_limitations",
    "stored_metrics",
    "with_requested_metrics",
]
