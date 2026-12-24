"""Bounded verification that the topics a runtime uses exist.

A missing topic is a configuration error, not a transient condition. Without
this check a consumer whose ``KAFKA_INPUT_TOPIC`` is misspelled subscribes to a
name the broker never has, ``poll`` returns ``UNKNOWN_TOPIC_OR_PART`` forever,
and the process looks healthy while consuming nothing. The same is true for a
retry/DLQ topic that was never provisioned.

Startup therefore asks the broker for cluster metadata inside a fixed deadline
and exits as a configuration error, naming the topics, when one is absent.

Mid-run, ``UNKNOWN_TOPIC_OR_PART`` is still treated as transient: topic metadata
can lag a leader election or a just-created topic, and no record was delivered,
so nothing can be lost by waiting. The wait is bounded, though. When a topic
stays unavailable for ``topic_unavailable_timeout_seconds`` the monitor raises a
runtime error, so an operator sees a failing process instead of a silent one.
Warnings are rate limited so a long outage does not fill the log.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence

from .config import KafkaConfigurationError

logger = logging.getLogger(__name__)

DEFAULT_STARTUP_TIMEOUT_SECONDS = 10.0
DEFAULT_UNAVAILABLE_TIMEOUT_SECONDS = 300.0
DEFAULT_WARNING_INTERVAL_SECONDS = 30.0
DEFAULT_POLL_INTERVAL_SECONDS = 0.5


class KafkaTopicNotFoundError(KafkaConfigurationError):
    """A topic the runtime needs does not exist; startup must exit 2."""


class KafkaTopicUnavailableError(RuntimeError):
    """The broker never answered the topic check, or a topic stayed absent."""


def missing_topics(
    available: Iterable[str],
    required: Iterable[str],
) -> tuple[str, ...]:
    """The required topics absent from ``available``, sorted and de-duplicated."""
    present = set(available)
    return tuple(sorted({name for name in required if name not in present}))


def require_topics(
    available: Callable[[float], Iterable[str]],
    required: Sequence[str],
    *,
    timeout_s: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
    interval_s: float = DEFAULT_POLL_INTERVAL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Block until every required topic exists, or raise at the deadline.

    ``available`` receives the remaining time and returns the broker's topic
    names. A metadata failure means "not yet": the broker may still be electing
    a controller, and the deadline decides. If metadata never succeeded, this
    raises :class:`KafkaTopicUnavailableError` (a runtime failure) rather than
    calling the topics missing (a configuration error).
    """
    names = tuple(dict.fromkeys(required))

    if not names:
        return

    deadline = clock() + max(timeout_s, 0.0)
    last_error: BaseException | None = None
    answered = False

    while True:
        remaining = max(deadline - clock(), 0.0)

        try:
            available_names = available(remaining)
        except Exception as exc:  # noqa: BLE001 - reported after the deadline
            last_error = exc
        else:
            answered = True
            missing = missing_topics(available_names, names)

            if not missing:
                return

            if clock() >= deadline:
                raise KafkaTopicNotFoundError(
                    "Kafka topics do not exist: "
                    + ", ".join(missing)
                    + ". Create them before starting this runtime."
                )

        if clock() >= deadline:
            if answered:
                missing = missing_topics((), names)
                raise KafkaTopicNotFoundError(
                    "Kafka topics do not exist: "
                    + ", ".join(missing)
                    + ". Create them before starting this runtime."
                )

            raise KafkaTopicUnavailableError(
                "Kafka metadata could not be read within "
                f"{timeout_s} seconds "
                f"({type(last_error).__name__ if last_error else 'no response'})."
            )

        sleep(interval_s)


class TopicAvailabilityMonitor:
    """Tracks how long the topics of one runtime have been unavailable.

    ``record_unavailable`` is called when the broker reports a missing topic
    (or when metadata cannot be read) and ``record_available`` when a poll
    proves the topic set is usable again. The first moment of unavailability is
    remembered, so intermittent single alarms do not restart the clock. Once
    the configured window has elapsed without a successful poll, the monitor
    raises :class:`KafkaTopicUnavailableError`.
    """

    def __init__(
        self,
        *,
        unavailable_timeout_s: float = DEFAULT_UNAVAILABLE_TIMEOUT_SECONDS,
        warning_interval_s: float = DEFAULT_WARNING_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if unavailable_timeout_s <= 0:
            raise ValueError("unavailable_timeout_s must be positive")

        if warning_interval_s <= 0:
            raise ValueError("warning_interval_s must be positive")

        self._timeout = float(unavailable_timeout_s)
        self._warning_interval = float(warning_interval_s)
        self._clock = clock
        self._since: float | None = None
        self._last_warning: float | None = None
        self._missing: tuple[str, ...] = ()

    @property
    def unavailable_for(self) -> float:
        if self._since is None:
            return 0.0

        return max(self._clock() - self._since, 0.0)

    def record_unavailable(self, missing: Sequence[str]) -> None:
        """Note that ``missing`` is unavailable and raise past the deadline."""
        now = self._clock()
        self._missing = tuple(sorted(set(missing)))

        if self._since is None:
            self._since = now
        elif (
            self._last_warning is None
            or now - self._last_warning >= self._warning_interval
        ):
            logger.warning(
                "Kafka topics are still unavailable after %.0fs: %s",
                now - self._since,
                ", ".join(self._missing),
            )
            self._last_warning = now

        if now - self._since >= self._timeout:
            raise KafkaTopicUnavailableError(
                "Kafka topics stayed unavailable for "
                f"{now - self._since:.0f}s (limit {self._timeout:.0f}s): "
                + ", ".join(self._missing)
            )

    def record_available(self) -> None:
        """A poll succeeded, so the clock starts again on the next outage."""
        self._since = None
        self._last_warning = None
        self._missing = ()


__all__ = [
    "DEFAULT_STARTUP_TIMEOUT_SECONDS",
    "DEFAULT_UNAVAILABLE_TIMEOUT_SECONDS",
    "DEFAULT_WARNING_INTERVAL_SECONDS",
    "KafkaTopicNotFoundError",
    "KafkaTopicUnavailableError",
    "TopicAvailabilityMonitor",
    "missing_topics",
    "require_topics",
]
