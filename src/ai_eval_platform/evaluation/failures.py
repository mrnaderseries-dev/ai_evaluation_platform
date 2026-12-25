from __future__ import annotations

from enum import StrEnum


class MeasurementFailureKind(StrEnum):
    PROVIDER_ERROR = "provider_error"
    TIMEOUT = "timeout"
    INVALID_OUTPUT = "invalid_output"
    MISSING_INPUT = "missing_input"
    UNAVAILABLE_CONTEXT = "unavailable_context"
    AGENT_REFUSED = "agent_refused"


def failure_kind_of(exc: BaseException) -> MeasurementFailureKind | None:
    kind = getattr(exc, "failure_kind", None)

    if isinstance(kind, MeasurementFailureKind):
        return kind

    return None


__all__ = ["MeasurementFailureKind", "failure_kind_of"]
