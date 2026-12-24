from __future__ import annotations

from math import isfinite


def normalize_total_latency_ms(value: object) -> tuple[int | None, str | None]:
    if type(value) is int:
        if value < 0:
            return None, "InvalidLatencyValue"

        try:
            float(value)
        except OverflowError:
            return None, "InvalidLatencyValue"

        return value, None

    if type(value) is float:
        if not isfinite(value):
            return None, "NonFiniteLatencyValue"

        if value < 0.0:
            return None, "InvalidLatencyValue"

        if not value.is_integer():
            return None, "InvalidLatencyValue"

        return int(value), None

    return None, "InvalidLatencyValue"


def latency_phase_error(value: object) -> str | None:
    if type(value) not in (int, float):
        return "InvalidLatencyValue"

    try:
        number = float(value)
    except OverflowError:
        return "InvalidLatencyValue"

    if not isfinite(number):
        return "NonFiniteLatencyValue"

    if number < 0.0:
        return "InvalidLatencyValue"

    return None
