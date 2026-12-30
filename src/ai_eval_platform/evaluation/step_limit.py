from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .run_performance import measure_run


class StepState(StrEnum):
    WITHIN = "WITHIN"
    OVER = "OVER"
    NO_LIMIT = "NO_LIMIT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class StepCheck:
    steps: int | None
    max_steps: int | None
    state: StepState


def check_steps(events: Iterable[Any], max_steps: int | None) -> StepCheck:
    steps = measure_run(events, started_at=None, ended_at=None).model_calls

    if steps is None:
        state = StepState.UNKNOWN
    elif max_steps is None:
        state = StepState.NO_LIMIT
    elif steps > max_steps:
        state = StepState.OVER
    else:
        state = StepState.WITHIN

    return StepCheck(steps, max_steps, state)


__all__ = ["StepCheck", "StepState", "check_steps"]
