"""Kafka outcomes with metric deltas, plus metrics-down isolation."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from ai_eval_platform.ingestion.delivery_classifier import DeliveryClassifier
from ai_eval_platform.ingestion.dlq import DeadLetterQueue
from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.ingestion.kafka_consumer import KafkaEventConsumer
from ai_eval_platform.ingestion.retry_policy import RetryConfig, RetryPolicy
from ai_eval_platform.ingestion.retry_publisher import RetryPublisher
from ai_eval_platform.observability import metrics

from tests.ingestion.conftest import (
    FakeConsumer,
    RecordingProducer,
    make_record,
    valid_event_bytes,
)
from tests.observability.helpers import value


class NoopRouter:
    def route(self, event: Any) -> None:
        return None


class RaisingRouter:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def route(self, event: Any) -> None:
        raise self.error


class TransientDBError(Exception):
    pass


@contextmanager
def fake_session_scope():
    yield object()


def build_consumer(*, router: Any = None) -> tuple[KafkaEventConsumer, FakeConsumer, RecordingProducer]:
    consumer = FakeConsumer()
    producer = RecordingProducer()
    router = router or NoopRouter()

    sut = KafkaEventConsumer(
        consumer=consumer,
        validator=EventValidator(),
        router=router,
        session_factory=fake_session_scope,
        handler_factory=lambda _session: router,
        classifier=DeliveryClassifier(),
        retry_policy=RetryPolicy(RetryConfig(max_attempts=3)),
        retry_publisher=RetryPublisher(producer, "events.retry"),
        dlq=DeadLetterQueue(producer, "events.dlq"),
    )
    return sut, consumer, producer


def _events(outcome: str) -> float:
    return value(metrics.EVENTS_PROCESSED.name, outcome=outcome)


def test_ack_is_counted_after_the_handler_and_committed():
    sut, consumer, producer = build_consumer()

    before = _events("ack")
    outcome = sut.process(make_record(valid_event_bytes()))

    assert outcome.action.value == "accept"
    assert outcome.committed is True
    assert consumer.commit_count == 1
    assert producer.call_count == 0
    assert _events("ack") == before + 1


def test_transient_failure_is_counted_as_retry():
    sut, consumer, producer = build_consumer(
        router=RaisingRouter(TransientDBError("db down"))
    )

    before = _events("retry")
    outcome = sut.process(make_record(valid_event_bytes()))

    assert outcome.action.value == "retry"
    assert outcome.committed is True
    assert producer.published[0]["topic"] == "events.retry"
    assert _events("retry") == before + 1
    assert consumer.commit_count == 1


def test_invalid_record_is_counted_as_dlq():
    sut, consumer, producer = build_consumer()

    before = _events("dlq")
    outcome = sut.process(make_record(b"\xff\xfe\x00"))

    assert outcome.action.value == "dlq"
    assert outcome.committed is True
    assert consumer.commit_count == 1
    assert producer.published[0]["topic"] == "events.dlq"
    assert _events("dlq") == before + 1


def test_a_broken_metrics_backend_does_not_change_delivery(monkeypatch):
    class BrokenMetric:
        def labels(self, **kwargs):
            raise RuntimeError("metrics backend is down")

        def inc(self, *args, **kwargs):
            raise RuntimeError("metrics backend is down")

    monkeypatch.setattr(metrics, "EVENTS_PROCESSED", BrokenMetric())

    sut, consumer, producer = build_consumer()
    outcome = sut.process(make_record(valid_event_bytes()))

    assert outcome.action.value == "accept"
    assert outcome.committed is True
    assert consumer.commit_count == 1
    assert producer.call_count == 0
