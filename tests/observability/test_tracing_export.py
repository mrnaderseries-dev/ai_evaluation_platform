"""Spans, parent relationships and W3C propagation with an in-memory exporter."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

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
    valid_event_bytes,
)


class NoopRouter:
    def route(self, event: Any) -> None:
        return None


@contextmanager
def fake_session_scope():
    yield object()


def _span_list(exporter) -> list:
    return list(exporter.get_finished_spans())


def test_span_tree_and_attribute_filtering(otel_spans):
    otel_spans.clear()

    with tracing.span(
        "http.request",
        attributes={"route": "/api/v1/run", "prompt": "CANARY-PROMPT"},
    ) as parent:
        with tracing.span(
            "evaluation.job", attributes={"execution_id": "exec-1"}
        ) as child:
            with tracing.span("evaluation.judge_call") as grandchild:
                assert grandchild is not None

    spans = {span.name: span for span in _span_list(otel_spans)}

    assert set(spans) == {
        "http.request",
        "evaluation.job",
        "evaluation.judge_call",
    }
    assert spans["evaluation.job"].parent.span_id == parent.context.span_id
    assert (
        spans["evaluation.judge_call"].parent.span_id
        == child.context.span_id
    )
    assert spans["evaluation.job"].context.trace_id == parent.context.trace_id

    attributes = spans["http.request"].attributes
    assert attributes["route"] == "/api/v1/run"
    assert "prompt" not in attributes
    assert "CANARY-PROMPT" not in str(attributes)


def test_producer_headers_are_extracted_by_the_kafka_consumer(otel_spans):
    otel_spans.clear()
    consumer = FakeConsumer()
    producer = RecordingProducer()
    publisher = RetryPublisher(producer, "events.retry")
    router = NoopRouter()

    with tracing.span("producer.send") as producer_span:
        headers = tracing.current_trace_headers()
        publisher.publish(
            source=make_record(),
            attempt=1,
            due_at=datetime.now(timezone.utc),
        )

    assert "traceparent" in headers
    assert "traceparent" in producer.published[0]["headers"]

    sut = KafkaEventConsumer(
        consumer=consumer,
        validator=EventValidator(),
        router=router,
        session_factory=fake_session_scope,
        handler_factory=lambda _session: router,
        classifier=DeliveryClassifier(),
        retry_policy=RetryPolicy(RetryConfig(max_attempts=3)),
        retry_publisher=publisher,
        dlq=DeadLetterQueue(producer, "events.dlq"),
    )

    sut.process(
        make_record(valid_event_bytes(event_id="evt-trace"), headers=headers)
    )

    spans = {span.name: span for span in _span_list(otel_spans)}

    assert "kafka.record" in spans
    assert spans["kafka.record"].context.trace_id == producer_span.context.trace_id
    assert spans["kafka.record"].parent.span_id == producer_span.context.span_id


def test_no_exporter_is_still_a_safe_no_op():
    with tracing.span(
        "no.exporter",
        attributes={"prompt": "CANARY", "route": "/x"},
        headers={"traceparent": "invalid"},
    ) as current:
        assert current is not None

    headers: dict[str, str] = {}
    tracing.inject_headers(headers)
