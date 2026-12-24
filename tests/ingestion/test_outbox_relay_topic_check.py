"""The relay's mid-run topic check resolves everything it uses.

`_check_relay_topics` runs inside the relay loop, and the loop's broad
`except Exception` turns any error there into a silent exit code ``1``. It once
referenced `missing_topics` without importing it in the module scope, so every
check that reached the comparison died with `NameError` and the relay looked
like a start-up failure with an empty log.

These tests pin the whole path: the no-pending short circuit, the all-present
case, the missing case that actually calls `missing_topics`, and the broker
failure case. The last test drives the real `TopicAvailabilityMonitor`, so a
change that stops reporting missing topics in the shape the monitor accepts
also fails here.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.entrypoints.outbox_relay import _check_relay_topics
from ai_eval_platform.infrastructure.kafka.topics import (
    KafkaTopicUnavailableError,
    TopicAvailabilityMonitor,
)


class _Settings:
    topic_check_timeout_seconds = 3.5


class _Relay:
    def __init__(self, pending: tuple[str, ...]) -> None:
        self._pending = pending
        self.calls = 0

    def pending_topics(self) -> tuple[str, ...]:
        self.calls += 1
        return self._pending


class _Producer:
    def __init__(self, available: tuple[str, ...]) -> None:
        self._available = available
        self.timeouts: list[float] = []

    def topic_names(self, timeout_s: float = 10.0) -> frozenset[str]:
        self.timeouts.append(timeout_s)
        return frozenset(self._available)


class _UnreadableProducer:
    def topic_names(self, timeout_s: float = 10.0) -> frozenset[str]:
        raise RuntimeError("broker metadata unavailable")


class _Monitor:
    def __init__(self) -> None:
        self.available = 0
        self.unavailable: list[tuple[str, ...]] = []

    def record_available(self) -> None:
        self.available += 1

    def record_unavailable(self, missing) -> None:
        self.unavailable.append(tuple(missing))


def test_a_relay_with_no_pending_rows_never_queries_the_broker() -> None:
    relay = _Relay(())
    monitor = _Monitor()

    _check_relay_topics(relay, _UnreadableProducer(), _Settings(), monitor)

    assert relay.calls == 1
    assert monitor.available == 1
    assert monitor.unavailable == []


def test_present_topics_are_reported_available_at_the_configured_timeout() -> None:
    relay = _Relay(("ai.events", "ai.events.retry"))
    producer = _Producer(("ai.events", "ai.events.retry", "ai.events.dlq"))
    monitor = _Monitor()

    _check_relay_topics(relay, producer, _Settings(), monitor)

    assert producer.timeouts == [3.5]
    assert monitor.available == 1
    assert monitor.unavailable == []


def test_only_the_absent_pending_topics_are_reported_unavailable() -> None:
    relay = _Relay(("ai.events", "ai.events.retry", "ai.events.dlq"))
    monitor = _Monitor()

    _check_relay_topics(relay, _Producer(("ai.events",)), _Settings(), monitor)

    assert monitor.available == 0
    assert monitor.unavailable == [("ai.events.dlq", "ai.events.retry")]


def test_an_unreadable_broker_reports_every_pending_topic_unavailable() -> None:
    relay = _Relay(("ai.events", "ai.events.retry"))
    monitor = _Monitor()

    _check_relay_topics(relay, _UnreadableProducer(), _Settings(), monitor)

    assert monitor.available == 0
    assert monitor.unavailable == [("ai.events", "ai.events.retry")]


def test_the_real_monitor_raises_once_absent_topics_outlast_the_deadline() -> None:
    now = 0.0
    monitor = TopicAvailabilityMonitor(
        unavailable_timeout_s=5.0,
        clock=lambda: now,
    )
    relay = _Relay(("ai.events", "ai.events.retry"))

    _check_relay_topics(relay, _Producer(("ai.events",)), _Settings(), monitor)

    assert monitor.unavailable_for == 0.0

    now = 6.0

    with pytest.raises(KafkaTopicUnavailableError) as excinfo:
        _check_relay_topics(relay, _Producer(("ai.events",)), _Settings(), monitor)

    assert "ai.events.retry" in str(excinfo.value)


def test_the_real_monitor_clears_once_every_topic_reappears() -> None:
    now = 0.0
    monitor = TopicAvailabilityMonitor(unavailable_timeout_s=5.0, clock=lambda: now)
    relay = _Relay(("ai.events", "ai.events.retry"))

    _check_relay_topics(relay, _Producer(("ai.events",)), _Settings(), monitor)

    now = 4.0

    _check_relay_topics(
        relay,
        _Producer(("ai.events", "ai.events.retry")),
        _Settings(),
        monitor,
    )

    assert monitor.unavailable_for == 0.0

    now = 30.0

    _check_relay_topics(
        relay,
        _Producer(("ai.events", "ai.events.retry")),
        _Settings(),
        monitor,
    )

    assert monitor.unavailable_for == 0.0
