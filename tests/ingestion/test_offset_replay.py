from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from ai_eval_platform.entrypoints.composition import EventConsumerRuntime
from ai_eval_platform.infrastructure.kafka.config import KafkaSettings
from ai_eval_platform.infrastructure.kafka.consumer import KafkaConsumerClient
from ai_eval_platform.ingestion.delivery_classifier import (
    DeliveryAction,
    DeliveryClassifier,
)
from ai_eval_platform.ingestion.dlq import DeadLetterQueue
from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.ingestion.kafka_consumer import (
    ConsumerConfig,
    KafkaEventConsumer,
    ProcessingOutcome,
)
from ai_eval_platform.ingestion.kafka_record import KafkaRecord
from ai_eval_platform.ingestion.producer import RetryablePublishError
from ai_eval_platform.ingestion.retry_consumer import RetryConsumerLoop
from ai_eval_platform.ingestion.retry_dispatcher import (
    DispatchAction,
    RetryDispatcher,
)
from ai_eval_platform.ingestion.retry_policy import RetryConfig, RetryPolicy
from ai_eval_platform.ingestion.retry_publisher import RetryPublisher

from .conftest import RecordingProducer, make_record, valid_event_bytes
from .test_retry_consumer import (
    NOW,
    RETRY_TOPIC,
    FakeRetrySource,
    make_dispatcher,
    make_retry_record,
)


class _FakeTopicPartition:
    def __init__(self, topic, partition, offset=None):
        self.topic = topic
        self.partition = partition
        self.offset = offset


class _FakeLibConsumer:
    def __init__(self, config):
        self.config = config
        self.seeks = []
        self.position = 0

    def subscribe(self, topics, on_assign=None, on_revoke=None):
        return None

    def commit(self, offsets=None, asynchronous=True):
        return None

    def seek(self, partition):
        self.seeks.append(partition)

    def poll(self, timeout=None):
        self.position += 1
        return SimpleNamespace(
            error=lambda: None,
            key=lambda: b"run-1",
            headers=lambda: [],
            timestamp=lambda: (1, 1),
            topic=lambda: "ai.events",
            partition=lambda: 0,
            offset=lambda: self.position,
            value=lambda: b"{}",
        )

    def close(self):
        return None


class _FakeKafkaModule:
    Consumer = _FakeLibConsumer
    TopicPartition = _FakeTopicPartition
    TIMESTAMP_NOT_AVAILABLE = -1


def _settings() -> KafkaSettings:
    return KafkaSettings(
        bootstrap_servers="127.0.0.1:9092",
        group_id="group",
        input_topic="ai.events",
        dlq_topic="ai.events.dlq",
        retry_topic="ai.events.retry",
    )


def test_client_does_not_retain_polled_records(monkeypatch):
    monkeypatch.setattr(
        "ai_eval_platform.infrastructure.kafka.consumer.require_confluent_kafka",
        lambda: _FakeKafkaModule,
    )
    client = KafkaConsumerClient(_settings())

    for _ in range(100):
        assert len(client.poll(0.0)) == 1

    assert not hasattr(client, "_pending")


def test_client_seek_rewinds_the_underlying_partition(monkeypatch):
    monkeypatch.setattr(
        "ai_eval_platform.infrastructure.kafka.consumer.require_confluent_kafka",
        lambda: _FakeKafkaModule,
    )
    client = KafkaConsumerClient(_settings())

    client.seek("ai.events", 2, 17)

    partition = client._consumer.seeks[0]
    assert (partition.topic, partition.partition, partition.offset) == (
        "ai.events",
        2,
        17,
    )


def test_client_seek_rejects_invalid_offsets_and_closed_consumers(monkeypatch):
    monkeypatch.setattr(
        "ai_eval_platform.infrastructure.kafka.consumer.require_confluent_kafka",
        lambda: _FakeKafkaModule,
    )
    client = KafkaConsumerClient(_settings())

    with pytest.raises(ValueError):
        client.seek("ai.events", 0, -1)

    client.close()

    with pytest.raises(RuntimeError):
        client.seek("ai.events", 0, 0)


def test_consumer_config_validates_failure_backoff_bounds():
    with pytest.raises(ValueError):
        ConsumerConfig(failure_backoff_initial_seconds=0.0)

    with pytest.raises(ValueError):
        ConsumerConfig(failure_backoff_max_seconds=0.0)

    with pytest.raises(ValueError):
        ConsumerConfig(
            failure_backoff_initial_seconds=2.0,
            failure_backoff_max_seconds=1.0,
        )


class _FlakyProducer:
    def __init__(self):
        self.fail = True
        self.published = []

    def publish(
        self,
        *,
        topic: str,
        value: bytes,
        key: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        if self.fail:
            self.fail = False
            raise RetryablePublishError("broker down")

        self.published.append(
            {
                "topic": topic,
                "value": value,
                "key": key,
                "headers": headers or {},
            }
        )


class _ReplayingSource:
    def __init__(self, records: list[KafkaRecord]) -> None:
        self._all = list(records)
        self._records = list(records)
        self.commits: list[tuple[str, int, int]] = []
        self.seeks: list[tuple[str, int, int]] = []
        self.closed = False

    def subscribe(self, **hooks: Any) -> None:
        return None

    def poll(self, timeout_s: float) -> list[KafkaRecord]:
        if not self._records:
            return []
        return [self._records.pop(0)]

    def commit(self, positions: Any) -> None:
        self.commits.extend(
            (position.topic, position.partition, position.next_offset)
            for position in positions
        )

    def seek(self, topic: str, partition: int, offset: int) -> None:
        self.seeks.append((topic, partition, offset))
        for record in self._all:
            if (
                record.topic == topic
                and record.partition == partition
                and record.offset == offset
            ):
                self._records.insert(0, record)
                return

    def is_revoked(self, topic: str, partition: int) -> bool:
        return False

    def close(self) -> None:
        self.closed = True


class _NoopRouter:
    def route(self, event: Any) -> None:
        return None


@contextmanager
def _session_scope():
    yield object()


def _build_consumer(
    *,
    consumer: _ReplayingSource,
    producer: Any,
    sleeper: Any,
) -> KafkaEventConsumer:
    return KafkaEventConsumer(
        consumer=consumer,
        validator=EventValidator(),
        router=_NoopRouter(),
        session_factory=_session_scope,
        handler_factory=lambda _session: _NoopRouter(),
        classifier=DeliveryClassifier(),
        retry_policy=RetryPolicy(RetryConfig(max_attempts=3)),
        retry_publisher=RetryPublisher(producer, "ai.events.retry"),
        dlq=DeadLetterQueue(producer, "ai.events.dlq"),
        config=ConsumerConfig(
            poll_timeout_seconds=0.01,
            failure_backoff_initial_seconds=0.25,
            failure_backoff_max_seconds=1.0,
        ),
        sleeper=sleeper,
    )


def test_failed_record_is_rewound_backed_off_and_replayed_before_later_offsets():
    producer = _FlakyProducer()
    source = _ReplayingSource(
        [
            KafkaRecord(
                topic="ai.events",
                partition=0,
                offset=0,
                value=b"\xff\xfe",
                key="run-1",
            ),
            KafkaRecord(
                topic="ai.events",
                partition=0,
                offset=1,
                value=valid_event_bytes(),
                key="run-1",
            ),
        ]
    )
    sleeps: list[float] = []
    sut = _build_consumer(
        consumer=source, producer=producer, sleeper=sleeps.append
    )

    outcomes = sut.run(max_records=3, idle_poll_limit=2)

    assert len(outcomes) == 3
    assert outcomes[0].committed is False
    assert outcomes[1].committed is True
    assert outcomes[2].committed is True
    assert source.seeks == [("ai.events", 0, 0)]
    assert source.commits == [
        ("ai.events", 0, 1),
        ("ai.events", 0, 2),
    ]
    assert sleeps == [0.25]


def test_runtime_rewinds_an_uncommitted_outcome_and_backs_off():
    source = _ReplayingSource(
        [
            KafkaRecord(
                topic="ai.events", partition=0, offset=0, value=b"bad", key="k"
            ),
            KafkaRecord(
                topic="ai.events",
                partition=0,
                offset=1,
                value=b"good",
                key="k",
            ),
        ]
    )

    class Handler:
        def __init__(self) -> None:
            self.calls: list[int] = []

        def process(self, record: KafkaRecord) -> ProcessingOutcome:
            self.calls.append(record.offset)
            if len(self.calls) == 1:
                return ProcessingOutcome(
                    action=DeliveryAction.RETRY,
                    committed=False,
                    attempt=0,
                    reason="publish failed",
                )
            return ProcessingOutcome(
                action=DeliveryAction.ACCEPT,
                committed=True,
                attempt=0,
                reason="accepted",
            )

    handler = Handler()
    sleeps: list[float] = []
    runtime = EventConsumerRuntime(
        source=source,
        handler=handler,
        producer=SimpleNamespace(close=lambda: None),
        poll_timeout_seconds=0.01,
        sleep=sleeps.append,
    )

    runtime.run(should_stop=lambda: len(handler.calls) >= 2)

    assert handler.calls == [0, 0]
    assert source.seeks == [("ai.events", 0, 0)]
    assert sleeps == [0.1]


def test_retry_deferred_record_seeks_back_before_pausing():
    source = FakeRetrySource(
        [
            make_retry_record(
                due_at=NOW + timedelta(minutes=5),
                partition=2,
                offset=7,
            )
        ]
    )
    loop = RetryConsumerLoop(
        source=source,
        dispatcher=make_dispatcher(RecordingProducer()),
    )

    loop.run(max_records=1)

    assert source.seeks == [(RETRY_TOPIC, 2, 7)]
    assert source.paused == [(RETRY_TOPIC, 2)]


def test_retry_deferred_record_is_replayed_at_the_same_offset_when_due():
    due_at = NOW + timedelta(minutes=5)
    clock = [NOW]
    record = make_retry_record(
        due_at=due_at, partition=1, offset=4
    )
    producer = RecordingProducer()
    dispatcher = RetryDispatcher(
        producer=producer,
        main_topic="ai.events",
        dlq_topic="ai.events.dlq",
        max_attempts=5,
        clock=lambda: clock[0],
    )

    class Source:
        def __init__(self) -> None:
            self.paused = False
            self.available = True
            self.polls = 0
            self.seeks = []
            self.commits = []

        def poll(self, timeout_s: float) -> list[KafkaRecord]:
            self.polls += 1
            if self.polls == 2:
                clock[0] = due_at
            if self.paused or not self.available:
                return []
            self.available = False
            return [record]

        def seek(self, topic: str, partition: int, offset: int) -> None:
            self.seeks.append((topic, partition, offset))
            self.available = True

        def pause(self, topic: str, partition: int) -> None:
            self.paused = True

        def resume(self, topic: str, partition: int) -> None:
            self.paused = False

        def commit(self, positions: Any) -> None:
            self.commits.extend(
                (p.topic, p.partition, p.next_offset) for p in positions
            )

        def close(self) -> None:
            return None

    source = Source()
    loop = RetryConsumerLoop(
        source=source, dispatcher=dispatcher, clock=lambda: clock[0]
    )

    outcomes = loop.run(max_records=2, idle_poll_limit=5)

    assert [outcome.action for outcome in outcomes] == [
        DispatchAction.DEFERRED,
        DispatchAction.FORWARDED,
    ]
    assert source.seeks == [(RETRY_TOPIC, 1, 4)]
    assert source.commits == [(RETRY_TOPIC, 1, 5)]
    assert producer.published[0]["topic"] == "ai.events"
