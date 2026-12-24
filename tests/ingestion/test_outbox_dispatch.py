"""The outbox is drained by a worker, and a failed publication is visible.

These tests exercise the real repository and a real SQLite database. The
producer is a double, which is exactly what the ``ConfirmedProducer`` protocol
exists for: the dispatcher only knows "publish returned" (durable) or "publish
raised" (not durable). Broker semantics themselves are not claimed here.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.ingestion.outbox import (
    DECISION_EVENT_ID_PREFIX,
    DECISION_EVENT_TYPE,
    OUTBOX_SCHEMA_VERSION,
    OutboxDispatcher,
    OutboxRelay,
    register_outbox_producer_factory,
    release_decision_event,
    relay_enabled_from_environment,
    start_outbox_relay_from_environment,
)
from ai_eval_platform.ingestion.producer import RetryablePublishError
from ai_eval_platform.storage.models import Base, OutboxEvent
from ai_eval_platform.storage.repositories import OutboxEventRepository

from tests.ingestion.conftest import RecordingProducer  # noqa: F401  (fixture type)


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng)

    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture()
def session_factory(engine):
    """A factory whose session commits on success, like ``session_scope``.

    ``Session`` used directly as a context manager only *closes*; a dispatcher
    needs the same commit-on-exit contract the application's unit of work has.
    """

    @contextmanager
    def factory():
        session = Session(engine, autoflush=False, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return factory


@pytest.fixture(autouse=True)
def _clear_producer_factory():
    register_outbox_producer_factory(None)
    yield
    register_outbox_producer_factory(None)


def enqueue(
    session_factory,
    *,
    event_id: str = "evt-1",
    message_key: str = "exec-1",
    payload: dict[str, Any] | None = None,
) -> str:
    with session_factory() as session:
        row, created = OutboxEventRepository(session).enqueue(
            event_id=event_id,
            aggregate_type="policy_decision",
            aggregate_id="dec-1",
            topic="release-decisions",
            message_key=message_key,
            payload=payload
            or {"event_type": DECISION_EVENT_TYPE, "decision_id": "dec-1"},
        )

    assert created

    return str(row.outbox_event_id)


def read_row(session_factory, outbox_event_id: str) -> OutboxEvent:
    with session_factory() as session:
        return OutboxEventRepository(session).get_required(outbox_event_id)


def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if predicate():
            return True

        time.sleep(0.01)

    return False


class SelectiveProducer:
    """Fails only for the message keys it was told to fail."""

    def __init__(self, failing_keys: set[str] | None = None) -> None:
        self.failing = set(failing_keys or ())
        self.calls: list[tuple[str, str | None]] = []
        self.headers: list[dict[str, str]] = []

    def publish(
        self,
        *,
        topic: str,
        value: bytes,
        key: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout_s: float = 30.0,
    ) -> None:
        key_text = key.decode("utf-8") if key else None
        self.calls.append((topic, key_text))
        self.headers.append(dict(headers or {}))

        if key_text in self.failing:
            raise RetryablePublishError(f"broker rejected key {key_text}")


# ---------------------------------------------------------------------------
# Successful delivery
# ---------------------------------------------------------------------------


def test_a_pending_row_is_published_and_then_marked(
    session_factory, producer: RecordingProducer
):
    outbox_event_id = enqueue(session_factory)
    dispatcher = OutboxDispatcher(session_factory, producer)

    report = dispatcher.dispatch_once()

    assert report.attempted == 1
    assert report.published == 1
    assert report.failed == 0
    assert report.pending_after == 0
    assert report.clean

    assert producer.call_count == 1
    sent = producer.payloads()[0]
    assert sent["event_type"] == DECISION_EVENT_TYPE
    assert sent["decision_id"] == "dec-1"

    row = read_row(session_factory, outbox_event_id)
    assert row.status == "published"
    assert row.published_at is not None
    assert row.attempts == 0
    assert row.last_error is None


def test_the_record_carries_the_event_id_for_consumer_dedupe(
    session_factory, producer: RecordingProducer
):
    enqueue(session_factory, event_id="release-decision:dec-1")

    OutboxDispatcher(session_factory, producer).dispatch_once()

    headers = producer.published[0]["headers"]
    assert headers["event_id"] == "release-decision:dec-1"
    assert headers["outbox_schema_version"] == OUTBOX_SCHEMA_VERSION
    assert headers["outbox_event_id"]
    assert producer.published[0]["key"] == b"exec-1"


def test_a_published_row_is_never_published_again(
    session_factory, producer: RecordingProducer
):
    enqueue(session_factory)
    dispatcher = OutboxDispatcher(session_factory, producer)

    dispatcher.dispatch_once()
    dispatcher.dispatch_once()

    assert producer.call_count == 1


def test_enqueue_is_idempotent_on_event_id(session_factory):
    with session_factory() as session:
        repository = OutboxEventRepository(session)
        first, created = repository.enqueue(
            event_id="release-decision:dec-1",
            aggregate_type="policy_decision",
            aggregate_id="dec-1",
            topic="release-decisions",
            message_key="exec-1",
            payload={"decision_id": "dec-1"},
        )
        second, created_again = repository.enqueue(
            event_id="release-decision:dec-1",
            aggregate_type="policy_decision",
            aggregate_id="dec-1",
            topic="release-decisions",
            message_key="exec-1",
            payload={"decision_id": "dec-1"},
        )

    assert created is True
    assert created_again is False
    assert first.outbox_event_id == second.outbox_event_id


# ---------------------------------------------------------------------------
# Failed delivery
# ---------------------------------------------------------------------------


def test_a_failed_publication_stays_pending_with_its_error(
    session_factory, producer: RecordingProducer
):
    producer.fail_with = RetryablePublishError("broker unavailable")
    outbox_event_id = enqueue(session_factory)

    report = OutboxDispatcher(session_factory, producer).dispatch_once()

    assert report.failed == 1
    assert report.published == 0
    assert report.pending_after == 1

    row = read_row(session_factory, outbox_event_id)
    assert row.status == "pending"
    assert row.attempts == 1
    assert "broker unavailable" in (row.last_error or "")
    assert row.published_at is None


def test_a_transient_failure_is_retried_and_then_delivered(
    session_factory, producer: RecordingProducer
):
    producer.fail_with = RetryablePublishError("broker unavailable")
    outbox_event_id = enqueue(session_factory)
    dispatcher = OutboxDispatcher(session_factory, producer)

    dispatcher.dispatch_once()
    producer.fail_with = None
    report = dispatcher.dispatch_once()

    assert report.published == 1

    row = read_row(session_factory, outbox_event_id)
    assert row.status == "published"
    assert row.attempts == 1  # the failed attempt is still recorded


def test_an_exhausted_row_is_not_retried_but_stays_visible(
    session_factory, producer: RecordingProducer
):
    producer.fail_with = RetryablePublishError("broker unavailable")
    outbox_event_id = enqueue(session_factory)
    dispatcher = OutboxDispatcher(session_factory, producer, max_attempts=1)

    dispatcher.dispatch_once()
    report = dispatcher.dispatch_once()

    assert report.attempted == 0  # not retried
    assert producer.call_count == 1

    backlog = dispatcher.backlog()
    assert backlog.pending == 1
    assert backlog.exhausted == 1
    assert backlog.max_attempts == 1
    assert backlog.draining is False
    assert backlog.oldest_pending_at is not None

    row = read_row(session_factory, outbox_event_id)
    assert row.status == "pending"
    assert row.attempts == 1


def test_one_failed_row_does_not_block_the_rest_of_the_batch(session_factory):
    producer = SelectiveProducer(failing_keys={"exec-bad"})
    good = enqueue(session_factory, event_id="evt-good", message_key="exec-good")
    bad = enqueue(session_factory, event_id="evt-bad", message_key="exec-bad")

    report = OutboxDispatcher(session_factory, producer).dispatch_once()

    assert report.attempted == 2
    assert report.published == 1
    assert report.failed == 1

    assert read_row(session_factory, good).status == "published"
    assert read_row(session_factory, bad).status == "pending"
    assert read_row(session_factory, bad).attempts == 1


# ---------------------------------------------------------------------------
# The relay
# ---------------------------------------------------------------------------


def test_the_relay_publishes_without_being_called(
    session_factory, producer: RecordingProducer
):
    enqueue(session_factory)
    relay = OutboxRelay(
        OutboxDispatcher(session_factory, producer), interval_seconds=0.02
    )

    relay.start()
    try:
        assert relay.running
        assert wait_until(lambda: producer.call_count == 1)
    finally:
        relay.stop()

    assert relay.running is False


def test_the_relay_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("AI_EVAL_OUTBOX_RELAY", raising=False)

    assert relay_enabled_from_environment() is False
    assert start_outbox_relay_from_environment() is None


def test_an_enabled_relay_without_a_producer_does_not_start(monkeypatch):
    monkeypatch.setenv("AI_EVAL_OUTBOX_RELAY", "1")

    assert start_outbox_relay_from_environment() is None


def test_an_enabled_and_wired_relay_starts(monkeypatch, session_factory):
    monkeypatch.setenv("AI_EVAL_OUTBOX_RELAY", "true")
    monkeypatch.setenv("AI_EVAL_OUTBOX_INTERVAL_SECONDS", "0.02")
    producer = RecordingProducer()
    register_outbox_producer_factory(lambda: producer)
    enqueue(session_factory)

    relay = start_outbox_relay_from_environment(session_factory=session_factory)

    assert relay is not None
    try:
        assert relay.running
        assert wait_until(lambda: producer.call_count == 1)
    finally:
        relay.stop()


# ---------------------------------------------------------------------------
# The decision envelope
# ---------------------------------------------------------------------------


def test_the_decision_envelope_is_derived_from_persisted_facts():
    from datetime import datetime, timezone

    event_id, payload = release_decision_event(
        decision_id="dec-1",
        execution_id="exec-1",
        plan_id="plan-1",
        evidence_bundle_id="bundle-1",
        outcome="blocked",
        rule_id="statistical_metric_regression",
        reasons=("groundedness regressed",),
        missing_requirements=("groundedness.metric:groundedness",),
        policy_name="release",
        policy_version="2.0.0",
        policy_content_hash="hash-1",
        candidate_version_id="v2",
        baseline_version_id="v1",
        evidence_ids=("ev-1",),
        decided_at=datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc),
    )

    assert event_id == f"{DECISION_EVENT_ID_PREFIX}dec-1"
    assert payload["schema_version"] == OUTBOX_SCHEMA_VERSION
    assert payload["event_type"] == DECISION_EVENT_TYPE
    assert payload["event_id"] == event_id
    assert payload["outcome"] == "blocked"
    assert payload["missing_requirements"] == ["groundedness.metric:groundedness"]
    assert payload["decided_at"] == "2026-11-03T12:00:00+00:00"
