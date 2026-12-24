"""DLQ trace-header injection with payload and header parity."""

from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from ai_eval_platform.ingestion import dlq as dlq_module
from ai_eval_platform.ingestion.delivery_classifier import DeliveryClassifier
from ai_eval_platform.ingestion.dlq import DeadLetterQueue
from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.ingestion.kafka_consumer import KafkaEventConsumer
from ai_eval_platform.ingestion.retry_policy import RetryConfig, RetryPolicy
from ai_eval_platform.ingestion.retry_publisher import RetryPublisher
from ai_eval_platform.observability import tracing

from tests.ingestion.conftest import (
    FakeConsumer,
    RecordingProducer,
    make_record,
)

TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")
FIXED_NOW = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
FIXED_DLQ_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")


class NoopRouter:
    def route(self, event: Any) -> None:
        return None


@contextmanager
def fake_session_scope():
    yield object()


def _consumer(producer: RecordingProducer) -> KafkaEventConsumer:
    router = NoopRouter()
    return KafkaEventConsumer(
        consumer=FakeConsumer(),
        validator=EventValidator(),
        router=router,
        session_factory=fake_session_scope,
        handler_factory=lambda _session: router,
        classifier=DeliveryClassifier(),
        retry_policy=RetryPolicy(RetryConfig(max_attempts=3)),
        retry_publisher=RetryPublisher(producer, "events.retry"),
        dlq=DeadLetterQueue(producer, "events.dlq", clock=lambda: FIXED_NOW),
    )


def test_dlq_publish_injects_active_traceparent_without_changing_payload(
    otel_spans, monkeypatch
):
    otel_spans.clear()
    monkeypatch.setattr(dlq_module.uuid, "uuid4", lambda: FIXED_DLQ_ID)
    record = make_record(b"\xff\xfe\x00", offset=17)
    traced_producer = RecordingProducer()

    with tracing.span("test.dlq.producer") as parent:
        outcome = _consumer(traced_producer).process(record)

    assert outcome.committed is True
    assert parent is not None
    published = traced_producer.published[0]
    match = TRACEPARENT.fullmatch(published["headers"]["traceparent"])
    assert match is not None
    assert match.group(1) == f"{parent.context.trace_id:032x}"

    plain_producer = RecordingProducer()
    with monkeypatch.context() as patch:
        patch.setattr(tracing, "HAS_OPENTELEMETRY", False)
        plain_outcome = _consumer(plain_producer).process(record)

    assert plain_outcome.committed is True
    plain = plain_producer.published[0]
    assert "traceparent" not in plain["headers"]
    assert plain["value"] == published["value"]
    assert {
        key: value
        for key, value in plain["headers"].items()
        if key != "traceparent"
    } == {
        key: value
        for key, value in published["headers"].items()
        if key != "traceparent"
    }
