"""Rollout health probes.

Health is deliberately three-valued. Only ``healthy`` permits a rollout to
continue; ``unhealthy`` **and** ``unknown`` both stop it, because a probe that
cannot answer is not evidence of health.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Callable, Protocol, Sequence


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class HealthCheckResult:
    status: HealthStatus
    detail: str = ""
    checked_at: datetime | None = None


class HealthProbe(Protocol):
    """A probe for one rollout step of one artefact on one environment."""

    def check(
        self,
        *,
        environment_id: str,
        artifact_id: str,
        percentage: int,
    ) -> HealthCheckResult: ...


def probe_is_healthy(result: HealthCheckResult) -> bool:
    return result.status is HealthStatus.HEALTHY


class CallableHealthProbe:
    """Adapts a plain callable to the probe protocol."""

    def __init__(
        self,
        callback: Callable[..., HealthCheckResult],
    ) -> None:
        self._callback = callback

    def check(
        self,
        *,
        environment_id: str,
        artifact_id: str,
        percentage: int,
    ) -> HealthCheckResult:
        return self._callback(
            environment_id=environment_id,
            artifact_id=artifact_id,
            percentage=percentage,
        )


class StaticHealthProbe:
    """Always returns the same status; intended for tests and dry runs."""

    def __init__(
        self,
        status: HealthStatus = HealthStatus.HEALTHY,
        detail: str = "",
    ) -> None:
        self._status = status
        self._detail = detail

    def check(
        self,
        *,
        environment_id: str,
        artifact_id: str,
        percentage: int,
    ) -> HealthCheckResult:
        return HealthCheckResult(status=self._status, detail=self._detail)


class SequenceHealthProbe:
    """Returns scripted statuses in order.

    Once the script is exhausted the probe reports ``unknown``, which stops the
    rollout instead of silently reporting health.
    """

    def __init__(
        self,
        statuses: Sequence[HealthStatus],
        detail: str = "scripted probe",
    ) -> None:
        self._statuses = list(statuses)
        self._detail = detail

    def check(
        self,
        *,
        environment_id: str,
        artifact_id: str,
        percentage: int,
    ) -> HealthCheckResult:
        if not self._statuses:
            return HealthCheckResult(
                status=HealthStatus.UNKNOWN,
                detail="probe script exhausted",
            )

        return HealthCheckResult(
            status=self._statuses.pop(0),
            detail=self._detail,
        )


__all__ = [
    "CallableHealthProbe",
    "HealthCheckResult",
    "HealthProbe",
    "HealthStatus",
    "SequenceHealthProbe",
    "StaticHealthProbe",
    "probe_is_healthy",
]
