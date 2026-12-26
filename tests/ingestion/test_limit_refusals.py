"""An event above a limit reaches the dead letter topic and the ledger, and marks its run."""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ai_eval_platform.ingestion.delivery_classifier import DeliveryAction
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.ingestion.gap_support import consumer_for, document, encoded, gap_engine, gaps, sha256, store
from tests.storage.test_event_limits import limit, run_row


def _deliver(engine, item, **scopes):
    raw = encoded(item)
    producer = RecordingProducer()
    source = FakeConsumer()
    outcome = consumer_for(engine, source, producer, **scopes).process(make_record(raw))
    return raw, producer, source, outcome


@pytest.mark.parametrize(
    ("limits", "code"),
    [({"max_events": 1}, "EVENT_LIMIT_EXCEEDED"), ({"max_payload_bytes": 30}, "PAYLOAD_LIMIT_EXCEEDED")],
)
def test_a_refusal_is_dead_lettered_recorded_once_and_marks_the_run(gap_engine, limits, code):
    limit(gap_engine, **limits)
    store(gap_engine, document("a"))
    item = document("b", payload={"model_id": "m" * 40})

    for _ in range(2):
        raw, producer, source, outcome = _deliver(gap_engine, item)
        assert (outcome.action, outcome.committed) == (DeliveryAction.DLQ, True)
        (sent,) = producer.published
        body = json.loads(sent["value"])
        assert body["failure"]["code"] == code

    (row,) = gaps(gap_engine, "EVENT_REFUSED")
    assert (row.code, row.run_id, row.source_key) == (code, "run-1", sha256(raw))
    assert (row.profile_version, row.agent_version_id) == ("1", "av-t-1")
    assert run_row(gap_engine)[:2] == (1, True)


def test_a_mark_that_cannot_be_written_is_retried_and_never_committed_as_refused(gap_engine, monkeypatch):
    limit(gap_engine, max_events=1)
    store(gap_engine, document("a"))

    def broken(self, run_id):
        raise OperationalError("UPDATE", {}, RuntimeError("down"))

    monkeypatch.setattr(EventRepository, "mark_limit_refusal", broken)
    _raw, _producer, _source, outcome = _deliver(gap_engine, document("b"))
    assert outcome.action is DeliveryAction.RETRY
    assert gaps(gap_engine) == []


def test_a_broken_ledger_loses_neither_the_dead_letter_nor_the_mark(gap_engine):
    limit(gap_engine, max_events=1)
    store(gap_engine, document("a"))

    @contextmanager
    def no_ledger():
        raise RuntimeError("ledger down")
        yield

    _raw, producer, _source, outcome = _deliver(gap_engine, document("b"), ledger_scope=no_ledger)
    assert (outcome.action, outcome.committed, len(producer.published)) == (DeliveryAction.DLQ, True, 1)
    assert run_row(gap_engine).events_refused_by_limit is True


def test_an_event_within_the_limits_is_stored_as_before(gap_engine):
    limit(gap_engine, max_events=5, max_payload_bytes=1000)
    _raw, producer, _source, outcome = _deliver(gap_engine, document("a"))
    assert outcome.action is DeliveryAction.ACCEPT and producer.published == []
    with Session(gap_engine) as session:
        assert session.scalar(select(Event.event_id)) == "a"
        assert session.get(Run, "run-1").events_refused_by_limit is False
