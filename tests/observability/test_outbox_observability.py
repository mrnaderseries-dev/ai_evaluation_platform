"""Outbox outcomes, metric deltas, claim recovery and trace headers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ai_eval_platform.ingestion.outbox import OutboxDispatcher
from ai_eval_platform.observability import metrics
from ai_eval_platform.storage.models import OutboxEvent
from ai_eval_platform.storage.repositories import OutboxEventRepository

from tests.ingestion.conftest import RecordingProducer
from tests.observability.helpers import value
from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

NOW = datetime.now(timezone.utc)


def _enqueue(factory, event_id: str, payload: dict | None = None) -> str:
    with factory() as session:
        row, _ = OutboxEventRepository(session).enqueue(
            event_id=event_id,
            aggregate_type="release_decision",
            aggregate_id="decision-1",
            topic="release-decisions",
            message_key="run-1",
            payload=payload
            if payload is not None
            else {
                "event_id": event_id,
                "schema_version": "1.0",
                "event_type": "release.decision.recorded",
            },
        )
        return str(row.outbox_event_id)


def _row(factory, outbox_event_id: str):
    with factory() as session:
        return session.get(OutboxEvent, outbox_event_id)


def test_published_row_increments_the_counter_and_records_headers(session_factory):
    outbox_event_id = _enqueue(session_factory, "evt-published")
    producer = RecordingProducer()
    dispatcher = OutboxDispatcher(
        session_factory, producer, batch_size=10, owner="relay-test"
    )

    before = value(metrics.OUTBOX_PUBLISHED.name)
    report = dispatcher.dispatch_once()

    assert report.published == 1
    assert value(metrics.OUTBOX_PUBLISHED.name) == before + 1
    assert _row(session_factory, outbox_event_id).status == "published"

    headers = producer.published[0]["headers"]
    assert headers["event_id"] == "evt-published"
    assert headers["outbox_event_id"] == outbox_event_id
    assert headers["outbox_schema_version"] == "1.1"


def test_publish_failure_is_counted_and_the_row_stays_pending(session_factory):
    outbox_event_id = _enqueue(session_factory, "evt-failure")
    producer = RecordingProducer(fail_with=RuntimeError("broker down"))
    dispatcher = OutboxDispatcher(
        session_factory, producer, batch_size=10, owner="relay-test"
    )

    before = value(
        metrics.OUTBOX_PUBLISH_FAILURES.name, error_type="publish_error"
    )
    report = dispatcher.dispatch_once()

    assert report.failed == 1
    assert (
        value(metrics.OUTBOX_PUBLISH_FAILURES.name, error_type="publish_error")
        == before + 1
    )

    row = _row(session_factory, outbox_event_id)
    assert row.status == "pending"
    assert row.attempts == 1


def test_malformed_payload_is_counted_without_publishing(session_factory):
    outbox_event_id = _enqueue(session_factory, "evt-malformed", payload={})
    producer = RecordingProducer()
    dispatcher = OutboxDispatcher(
        session_factory, producer, batch_size=10, owner="relay-test"
    )

    before = value(
        metrics.OUTBOX_PUBLISH_FAILURES.name, error_type="malformed_payload"
    )
    report = dispatcher.dispatch_once()

    assert report.failed == 1
    assert (
        value(
            metrics.OUTBOX_PUBLISH_FAILURES.name,
            error_type="malformed_payload",
        )
        == before + 1
    )
    assert producer.call_count == 0

    row = _row(session_factory, outbox_event_id)
    assert row.status == "pending"
    assert row.attempts == 1


def test_a_lost_claim_is_not_acknowledged(session_factory):
    outbox_event_id = _enqueue(session_factory, "evt-lost")

    class LosingProducer(RecordingProducer):
        def publish(self, **kwargs):
            with session_factory() as session:
                row = session.get(OutboxEvent, outbox_event_id)
                row.claim_owner = "another-relay"
            return super().publish(**kwargs)

    dispatcher = OutboxDispatcher(
        session_factory, LosingProducer(), batch_size=10, owner="relay-test"
    )

    before = value(metrics.OUTBOX_PUBLISH_FAILURES.name, error_type="claim_lost")
    lost = value(metrics.LEASE_LOST.name, component="outbox")
    report = dispatcher.dispatch_once()

    assert report.published == 0
    assert (
        value(metrics.OUTBOX_PUBLISH_FAILURES.name, error_type="claim_lost")
        == before + 1
    )
    assert value(metrics.LEASE_LOST.name, component="outbox") == lost + 1

    row = _row(session_factory, outbox_event_id)
    assert row.status == "claimed"
    assert row.claim_owner == "another-relay"


def test_startup_recovery_releases_own_and_expired_claims_only(session_factory):
    own = _enqueue(session_factory, "evt-own")
    expired = _enqueue(session_factory, "evt-expired")
    live = _enqueue(session_factory, "evt-live")

    with session_factory() as session:
        session.get(OutboxEvent, own).status = "claimed"
        session.get(OutboxEvent, own).claim_owner = "relay-test"
        session.get(OutboxEvent, own).claim_expires_at = NOW + timedelta(hours=1)
        session.get(OutboxEvent, expired).status = "claimed"
        session.get(OutboxEvent, expired).claim_owner = "other-relay"
        session.get(OutboxEvent, expired).claim_expires_at = NOW - timedelta(
            minutes=5
        )
        session.get(OutboxEvent, live).status = "claimed"
        session.get(OutboxEvent, live).claim_owner = "other-relay"
        session.get(OutboxEvent, live).claim_expires_at = NOW + timedelta(hours=1)

    dispatcher = OutboxDispatcher(
        session_factory, RecordingProducer(), batch_size=10, owner="relay-test"
    )

    assert dispatcher.release_claims() == 2
    assert _row(session_factory, own).status == "pending"
    assert _row(session_factory, expired).status == "pending"
    assert _row(session_factory, live).status == "claimed"


def test_outbox_publish_injects_traceparent(session_factory, otel_spans):
    otel_spans.clear()
    _enqueue(session_factory, "evt-trace")
    producer = RecordingProducer()
    dispatcher = OutboxDispatcher(
        session_factory, producer, batch_size=10, owner="relay-test"
    )

    dispatcher.dispatch_once()

    headers = producer.published[0]["headers"]
    assert "traceparent" in headers
    assert len(headers["traceparent"].split("-")) == 4
