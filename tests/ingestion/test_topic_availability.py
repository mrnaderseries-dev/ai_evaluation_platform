"""A missing topic must fail, and a topic outage must not wait forever.

These are fake-client tests: they prove the deadline arithmetic and the exit
signals the runtimes act on, not broker behaviour. The real-broker half lives in
``tests/e2e/test_kafka_to_postgres.py`` (a wrong topic name exits 2).
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from ai_eval_platform.infrastructure.kafka.config import KafkaSettings
from ai_eval_platform.infrastructure.kafka.consumer import KafkaConsumerClient
from ai_eval_platform.infrastructure.kafka.topics import (
    KafkaTopicNotFoundError,
    KafkaTopicUnavailableError,
    TopicAvailabilityMonitor,
    missing_topics,
    require_topics,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Sleeps(FakeClock):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.advance(seconds)


def test_missing_topics_is_sorted_and_deduplicated():
    assert missing_topics({"b"}, ["c", "b", "a", "c"]) == ("a", "c")


def test_require_topics_waits_until_the_metadata_lists_every_topic():
    clock = FakeClock()
    sleep = Sleeps()
    answers = [frozenset({"input"}), frozenset({"input", "retry", "dlq"})]

    def available(timeout_s: float) -> frozenset[str]:
        clock.advance(1.0)
        return answers.pop(0)

    require_topics(
        available,
        ["input", "retry", "dlq"],
        timeout_s=10.0,
        clock=clock,
        sleep=sleep,
    )

    assert answers == []
    assert sleep.calls


def test_require_topics_raises_a_configuration_error_naming_missing_topics():
    clock = FakeClock()

    with pytest.raises(KafkaTopicNotFoundError) as excinfo:
        require_topics(
            lambda timeout_s: frozenset({"input"}),
            ["input", "retry", "dlq"],
            timeout_s=0.0,
            clock=clock,
            sleep=clock,
        )

    message = str(excinfo.value)
    assert "retry" in message
    assert "dlq" in message
    assert "input," not in message


def test_require_topics_distinguishes_an_unreadable_broker_from_missing_topics():
    clock = FakeClock()

    def unavailable(timeout_s: float) -> frozenset[str]:
        raise RuntimeError("no metadata")

    with pytest.raises(KafkaTopicUnavailableError):
        require_topics(
            unavailable,
            ["input"],
            timeout_s=0.0,
            clock=clock,
            sleep=clock,
        )


def test_the_monitor_raises_only_after_the_continuous_window():
    clock = FakeClock()
    monitor = TopicAvailabilityMonitor(
        unavailable_timeout_s=60.0,
        warning_interval_s=30.0,
        clock=clock,
    )

    monitor.record_unavailable(["ai.events"])
    clock.advance(59.0)
    monitor.record_unavailable(["ai.events"])

    assert monitor.unavailable_for == 59.0

    clock.advance(1.0)

    with pytest.raises(KafkaTopicUnavailableError) as excinfo:
        monitor.record_unavailable(["ai.events"])

    assert "ai.events" in str(excinfo.value)


def test_a_successful_poll_restarts_the_clock():
    clock = FakeClock()
    monitor = TopicAvailabilityMonitor(
        unavailable_timeout_s=10.0,
        warning_interval_s=1.0,
        clock=clock,
    )

    monitor.record_unavailable(["ai.events"])
    clock.advance(9.0)
    monitor.record_available()
    clock.advance(9.0)
    monitor.record_unavailable(["ai.events"])

    assert monitor.unavailable_for == 0.0


def test_warnings_are_rate_limited(caplog):
    clock = FakeClock()
    monitor = TopicAvailabilityMonitor(
        unavailable_timeout_s=100.0,
        warning_interval_s=30.0,
        clock=clock,
    )

    with caplog.at_level(logging.WARNING):
        monitor.record_unavailable(["ai.events"])
        clock.advance(5.0)
        monitor.record_unavailable(["ai.events"])
        clock.advance(5.0)
        monitor.record_unavailable(["ai.events"])
        clock.advance(30.0)
        monitor.record_unavailable(["ai.events"])

    messages = [record.getMessage() for record in caplog.records]

    assert len(messages) == 2
    assert "after 5s" in messages[0]
    assert "after 40s" in messages[1]


class FakeTopicPartition:
    def __init__(self, topic: str, partition: int, offset: int | None = None):
        self.topic = topic
        self.partition = partition
        self.offset = offset


class FakeClientConsumer:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.closed = False

    def subscribe(self, topics, on_assign=None, on_revoke=None) -> None:
        self.topics = list(topics)

    def list_topics(self, timeout=None):
        return SimpleNamespace(
            brokers={1: object()},
            topics={"ai.events": object()},
        )

    def poll(self, timeout=None):
        return None

    def commit(self, offsets=None, asynchronous=True) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeKafkaModule:
    Consumer = FakeClientConsumer
    TopicPartition = FakeTopicPartition
    TIMESTAMP_NOT_AVAILABLE = -1


class FakeKafkaError:
    def __init__(self, name: str) -> None:
        self._name = name

    def name(self) -> str:
        return self._name

    def __str__(self) -> str:
        return self._name


def make_settings(**overrides) -> KafkaSettings:
    values = dict(
        bootstrap_servers="127.0.0.1:9092",
        group_id="group",
        input_topic="ai.events",
        dlq_topic="ai.events.dlq",
        retry_topic="ai.events.retry",
        topic_unavailable_timeout_seconds=30.0,
    )
    values.update(overrides)
    return KafkaSettings(**values)


def test_the_consumer_turns_a_persistent_unknown_topic_into_a_runtime_error(
    monkeypatch,
):
    monkeypatch.setattr(
        "ai_eval_platform.infrastructure.kafka.consumer.require_confluent_kafka",
        lambda: FakeKafkaModule,
    )

    clock = FakeClock()
    client = KafkaConsumerClient(make_settings(), clock=clock)
    message = SimpleNamespace(
        error=lambda: FakeKafkaError("UNKNOWN_TOPIC_OR_PART")
    )

    monkeypatch.setattr(client._consumer, "poll", lambda timeout: message)

    assert client.poll(0.1) == []

    clock.advance(30.0)

    with pytest.raises(KafkaTopicUnavailableError):
        client.poll(0.1)


def test_the_consumer_topic_names_are_read_from_metadata(monkeypatch):
    monkeypatch.setattr(
        "ai_eval_platform.infrastructure.kafka.consumer.require_confluent_kafka",
        lambda: FakeKafkaModule,
    )

    client = KafkaConsumerClient(make_settings())

    assert client.topic_names(1.0) == frozenset({"ai.events"})
