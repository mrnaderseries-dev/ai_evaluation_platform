"""Rebalance hooks: assignment and revocation must control processing.

librdkafka can revoke a partition between a poll and the commit of a record
read from it. The adapter therefore tracks revocations, and both consumer
runtimes skip records whose partition was revoked: such a record is left
uncommitted, so its new owner processes it, instead of being acknowledged by a
member that no longer owns it.

The client is a fake, so this proves orchestration, not broker behaviour. The
real-broker path is covered by ``tests/integration/test_real_kafka_integration.py``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ai_eval_platform.entrypoints.composition import EventConsumerRuntime
from ai_eval_platform.infrastructure.kafka.config import KafkaSettings
from ai_eval_platform.infrastructure.kafka.consumer import KafkaConsumerClient
from ai_eval_platform.ingestion.kafka_record import KafkaRecord
from ai_eval_platform.ingestion.retry_consumer import RetryConsumerLoop
from ai_eval_platform.ingestion.retry_dispatcher import RetryDispatcher

from .conftest import RecordingProducer


class FakeTopicPartition:
    def __init__(self, topic: str, partition: int, offset: int | None = None):
        self.topic = topic
        self.partition = partition
        self.offset = offset


class FakeClientConsumer:
    def __init__(self, config):
        self.config = config
        self.subscribed = None
        self.assigned = []
        self.metadata_calls = 0
        self.commit_calls = []
        self.closed = False

    def subscribe(self, topics, on_assign=None, on_revoke=None):
        self.subscribed = (list(topics), on_assign, on_revoke)

    def assign(self, partitions):
        self.assigned = list(partitions)

    def list_topics(self, timeout=None):
        self.metadata_calls += 1
        return SimpleNamespace(brokers={1: object()})

    def poll(self, timeout_s):
        return None

    def commit(self, offsets=None, asynchronous=True):
        self.commit_calls.append(offsets)

    def pause(self, partitions):
        return None

    def resume(self, partitions):
        return None

    def close(self):
        self.closed = True


class FakeKafkaModule:
    Consumer = FakeClientConsumer
    TopicPartition = FakeTopicPartition
    KafkaException = Exception
    TIMESTAMP_NOT_AVAILABLE = -1


@pytest.fixture()
def settings() -> KafkaSettings:
    return KafkaSettings(
        bootstrap_servers="127.0.0.1:9092",
        group_id="group",
        input_topic="ai.events",
        dlq_topic="ai.events.dlq",
        retry_topic="ai.events.retry",
    )


@pytest.fixture()
def fake_kafka(monkeypatch):
    monkeypatch.setattr(
        "ai_eval_platform.infrastructure.kafka.consumer.require_confluent_kafka",
        lambda: FakeKafkaModule,
    )
    return FakeKafkaModule


def test_subscribe_installs_hooks_and_tracks_revocation(settings, fake_kafka):
    client = KafkaConsumerClient(settings)
    assigned = []
    revoked = []

    client.subscribe(on_assign=assigned.append, on_revoke=revoked.append)

    topics, on_assign, on_revoke = client._consumer.subscribed
    partition = FakeTopicPartition("ai.events", 0)

    assert topics == ["ai.events"]

    on_assign(client._consumer, [partition])

    assert client._consumer.assigned == [partition]
    assert assigned == [[partition]]
    assert client.is_revoked("ai.events", 0) is False

    on_revoke(client._consumer, [partition])

    assert revoked == [[partition]]
    assert client.is_revoked("ai.events", 0) is True

    on_assign(client._consumer, [partition])

    assert client.is_revoked("ai.events", 0) is False


def test_probe_raises_when_metadata_has_no_brokers(settings, fake_kafka, monkeypatch):
    client = KafkaConsumerClient(settings)

    monkeypatch.setattr(
        client._consumer,
        "list_topics",
        lambda timeout=None: SimpleNamespace(brokers={}),
    )

    with pytest.raises(RuntimeError):
        client.probe()


class FakeKafkaError:
    def __init__(self, name: str) -> None:
        self._name = name

    def name(self) -> str:
        return self._name

    def __str__(self) -> str:
        return self._name


def test_poll_waits_for_topic_metadata_instead_of_failing(
    settings, fake_kafka, monkeypatch
):
    client = KafkaConsumerClient(settings)
    message = SimpleNamespace(
        error=lambda: FakeKafkaError("UNKNOWN_TOPIC_OR_PART")
    )

    monkeypatch.setattr(client._consumer, "poll", lambda timeout: message)

    assert client.poll(0.1) == []


def test_poll_still_raises_for_other_message_errors(
    settings, fake_kafka, monkeypatch
):
    client = KafkaConsumerClient(settings)
    message = SimpleNamespace(error=lambda: FakeKafkaError("MSG_SIZE_TOO_LARGE"))

    monkeypatch.setattr(client._consumer, "poll", lambda timeout: message)

    with pytest.raises(RuntimeError):
        client.poll(0.1)


def make_record(topic: str = "ai.events", partition: int = 0, offset: int = 0):
    return KafkaRecord(
        topic=topic,
        partition=partition,
        offset=offset,
        value=b"{}",
        key="run-1",
    )


class FakeSource:
    def __init__(self, records, revoked=()):
        self._records = list(records)
        self._revoked = set(revoked)
        self.hooks = None
        self.exhausted = False
        self.closed = False

    def subscribe(self, **hooks):
        self.hooks = hooks

    def poll(self, timeout_s):
        if not self._records:
            self.exhausted = True
            return []

        return [self._records.pop(0)]

    def is_revoked(self, topic, partition):
        return (topic, partition) in self._revoked

    def close(self):
        self.closed = True


class RecordingHandler:
    def __init__(self):
        self.seen = []

    def process(self, record):
        self.seen.append(record.position)


class ClosableProducer:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_the_event_runtime_skips_records_from_revoked_partitions():
    source = FakeSource(
        [make_record(partition=0), make_record(partition=1, offset=1)],
        revoked={(("ai.events"), 0)},
    )
    handler = RecordingHandler()
    producer = ClosableProducer()

    runtime = EventConsumerRuntime(
        source=source,
        handler=handler,
        producer=producer,
    )

    runtime.run(should_stop=lambda: source.exhausted)
    runtime.close()

    assert handler.seen == ["ai.events[1]@1"]
    assert source.hooks is not None
    assert source.closed is True
    assert producer.closed is True


class FakeRetrySource:
    def __init__(self, records, revoked=()):
        self._records = list(records)
        self._revoked = set(revoked)
        self.committed = []
        self.closed = False

    def poll(self, timeout_s):
        if not self._records:
            return []

        return [self._records.pop(0)]

    def commit(self, positions):
        self.committed.append(list(positions))

    def seek(self, topic, partition, offset):
        return None

    def pause(self, topic, partition):
        return None

    def resume(self, topic, partition):
        return None

    def is_revoked(self, topic, partition):
        return (topic, partition) in self._revoked

    def close(self):
        self.closed = True


def test_the_retry_loop_never_dispatches_or_commits_a_revoked_record():
    producer = RecordingProducer()
    dispatcher = RetryDispatcher(
        producer=producer,
        main_topic="ai.events",
        dlq_topic="ai.events.dlq",
        max_attempts=5,
        clock=lambda: datetime(2026, 11, 7, tzinfo=timezone.utc),
    )
    source = FakeRetrySource(
        [make_record(topic="ai.events.retry", partition=2)],
        revoked={("ai.events.retry", 2)},
    )
    loop = RetryConsumerLoop(source=source, dispatcher=dispatcher)

    outcomes = loop.run(max_records=5, idle_poll_limit=1)

    assert outcomes == []
    assert producer.call_count == 0
    assert source.committed == []
