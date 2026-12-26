"""A refused event reaches the DLQ first; the ledger records it and can never stop it."""

from __future__ import annotations

import base64
import inspect
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from ai_eval_platform.entrypoints import composition
from ai_eval_platform.ingestion.retry_dispatcher import DispatchAction, RetryDispatcher
from ai_eval_platform.ingestion.retry_publisher import RetryRecord
from ai_eval_platform.storage.coverage_gaps import RefusedEventLedger

from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.ingestion.gap_support import (
    consumer_for,
    document,
    encoded,
    gap_engine,
    gaps,
    sha256,
)
from tests.ingestion.test_ingestion_db import make_session_scope

SECRET = "private-prompt-text"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


@contextmanager
def broken_scope():
    raise RuntimeError(SECRET)
    yield


@pytest.mark.parametrize(
    ("raw", "code", "run_id"),
    [
        (b"\xff\xfe", "INVALID_UTF8", None),
        (b"{", "INVALID_JSON", None),
        (b"[]", "NOT_A_JSON_OBJECT", None),
        (encoded(document("e-1", SECRET)), "INVALID_ENVELOPE", "run-1"),
        (encoded(document("e-1", payload={"x": SECRET})), "SCHEMA_VALIDATION_ERROR", "run-1"),
        (encoded(document("e-1", SECRET, run_id=SECRET)), "INVALID_ENVELOPE", None),
        (encoded(document("e-1", SECRET, run_id=["run-1"])), "INVALID_ENVELOPE", None),
        (encoded(document("e-1", SECRET, run_id="run-1\x00")), "INVALID_ENVELOPE", None),
        (encoded(document("e-1", SECRET, run_id="\ud800")), "INVALID_ENVELOPE", None),
    ],
)
def test_a_refused_record_is_dead_lettered_and_recorded_once(gap_engine, raw, code, run_id):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(gap_engine, source, producer)
    for offset in (0, 1):
        outcome = consumer.process(make_record(raw, offset=offset))
        assert (outcome.action.value, outcome.committed) == ("dlq", True)

    assert [item["failure"]["code"] for item in producer.payloads()] == [code, code]
    (row,) = gaps(gap_engine)
    assert (row.kind, row.code, row.stage) == ("EVENT_REFUSED", code, "validation")
    assert row.source_key == sha256(raw)
    assert row.run_id == run_id
    assert row.tenant_id == ("t-1" if run_id else None)
    assert row.agent_version_id == ("av-t-1" if run_id else None)
    assert SECRET not in json.dumps([str(value) for value in vars(row).values()])


def test_an_oversize_record_is_keyed_by_its_whole_content(gap_engine):
    raw = b"x" * 700_000
    source, producer = FakeConsumer(), RecordingProducer()
    consumer_for(gap_engine, source, producer).process(make_record(raw))
    (row,) = gaps(gap_engine)
    assert (row.code, row.source_key) == ("MESSAGE_TOO_LARGE", sha256(raw))


def test_an_event_refused_after_validation_is_recorded(gap_engine):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(gap_engine, source, producer)
    consumer.process(make_record(encoded(document("e-1"))))
    raw = encoded(document("e-1", payload={"model_id": "other"}))
    consumer.process(make_record(raw))
    (row,) = gaps(gap_engine)
    assert (row.kind, row.code, row.source_key, row.run_id) == (
        "EVENT_REFUSED",
        "EVENT_ID_CONFLICT",
        sha256(raw),
        "run-1",
    )


def test_a_ledger_failure_never_stops_the_dead_letter_and_logs_only_the_type(gap_engine, caplog):
    source, producer = FakeConsumer(), RecordingProducer()
    consumer = consumer_for(gap_engine, source, producer, ledger_scope=broken_scope)
    with caplog.at_level(logging.DEBUG):
        outcome = consumer.process(make_record(encoded(document("e-1", "nope")), offset=4))

    assert (outcome.action.value, outcome.committed) == ("dlq", True)
    assert len(producer.published) == 1
    assert source.committed_positions() == [("events", 0, 5)]
    assert gaps(gap_engine) == []
    (record,) = [r for r in caplog.records if r.message == "coverage gap could not be recorded"]
    assert record.fields["error_type"] == "RuntimeError"
    assert record.exc_info is None
    assert SECRET not in caplog.text


def test_the_dead_letter_is_published_before_the_ledger_and_the_offset_after(gap_engine):
    order = []

    class Producer(RecordingProducer):
        def publish(self, **kwargs):
            order.append("dlq")
            super().publish(**kwargs)

    class Source(FakeConsumer):
        def commit(self, positions):
            order.append("commit")
            super().commit(positions)

    @contextmanager
    def scope():
        order.append("ledger")
        with make_session_scope(gap_engine)() as session:
            yield session

    consumer_for(gap_engine, Source(), Producer(), ledger_scope=scope).process(make_record(b"{"))
    assert order == ["dlq", "ledger", "commit"]


def test_nothing_is_recorded_while_the_dead_letter_is_unconfirmed(gap_engine):
    source = FakeConsumer()
    producer = RecordingProducer(fail_with=RuntimeError("down"))
    outcome = consumer_for(gap_engine, source, producer).process(make_record(b"{"))
    assert not outcome.committed
    assert source.commit_count == 0
    assert gaps(gap_engine) == []


def _retry(raw, attempt):
    return make_record(
        RetryRecord(
            retry_id="r-1",
            attempt=attempt,
            due_at=NOW,
            source_topic="events",
            source_partition=0,
            source_offset=1,
            original_key="run-1",
            original_value_base64=base64.b64encode(raw).decode("ascii"),
        ).serialized(),
        topic="events.retry",
    )


def _dispatcher(producer, scope):
    return RetryDispatcher(
        producer=producer,
        main_topic="events",
        dlq_topic="events.dlq",
        max_attempts=3,
        clock=lambda: NOW,
        refused_events=RefusedEventLedger(scope),
    )


def test_the_retry_dispatcher_records_what_it_dead_letters(gap_engine):
    producer = RecordingProducer()
    dispatcher = _dispatcher(producer, make_session_scope(gap_engine))
    raw = encoded(document("e-1"))
    assert dispatcher.dispatch(_retry(raw, 3)).action is DispatchAction.DEAD_LETTERED
    assert dispatcher.dispatch(make_record(b"broken")).action is DispatchAction.DEAD_LETTERED

    assert [(row.code, row.stage, row.source_key, row.run_id) for row in gaps(gap_engine)] == [
        ("MALFORMED_RETRY_RECORD", "retry_dispatch", sha256(b"broken"), None),
        ("RETRY_EXHAUSTED", "retry_exhausted", sha256(raw), "run-1"),
    ]


def test_a_ledger_failure_never_stops_the_retry_dispatcher(gap_engine):
    producer = RecordingProducer()
    dispatcher = _dispatcher(producer, broken_scope)
    assert dispatcher.dispatch(make_record(b"broken")).action is DispatchAction.DEAD_LETTERED
    assert len(producer.published) == 1


def test_both_kafka_runtimes_are_built_with_the_ledger():
    for build in (composition.build_event_consumer, composition.build_retry_consumer):
        assert "refused_events=RefusedEventLedger(session_scope)" in inspect.getsource(build)
