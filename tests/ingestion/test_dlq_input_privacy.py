from __future__ import annotations

import base64
import json

import pytest

from ai_eval_platform.schemas.events.lifecycle_events import input_sha256

from tests.ingestion.conftest import FakeConsumer, RecordingProducer, make_record
from tests.ingestion.gap_support import consumer_for, document, encoded, gap_engine, gaps, sha256

TEXT = "zqx7marker private question"


def _dead(engine, raw):
    producer = RecordingProducer()
    consumer_for(engine, FakeConsumer(), producer).process(make_record(raw))
    (published,) = producer.published
    assert published["topic"] == "events.dlq"
    return json.loads(published["value"])


def _started(**payload):
    return document("s-1", "run_started", {"input_text": TEXT, "input_sha256": input_sha256(TEXT), **payload},
                    producer_id="adapter", sequence_number=1)


@pytest.mark.parametrize("payload", [{}, {"input_data_class": "CONFIDENTIAL"}, {"input_data_class": "public"},
                                     {"input_data_class": ["PUBLIC"]}, {"input_sha256": None}])
def test_a_refused_start_reaches_the_dead_letters_without_its_question(gap_engine, payload):
    raw = encoded(_started(**payload))
    record = _dead(gap_engine, raw)
    kept = base64.b64decode(record["raw"]["raw_payload_base64"])
    assert b"zqx7marker" not in kept and record["raw"]["byte_length"] == len(kept)
    stored = json.loads(kept)
    assert stored["payload"]["input_text"] is None
    assert stored["payload"]["input_sha256"] == input_sha256(TEXT)
    assert stored["event_id"] == "s-1" and stored["run_id"] == "run-1"
    assert "zqx7marker" not in json.dumps(record["failure"])
    (gap,) = gaps(gap_engine, "EVENT_REFUSED")
    assert gap.source_key == sha256(raw)


@pytest.mark.parametrize("raw", [
    encoded(_started(input_data_class="PUBLIC", unknown_fields=["nope"])),
    encoded(document("m-1", "model_called", {"model_id": 7})),
    b"\xff\xfe not json",
    b'{"event_type": "run_started", "payload": 5}',
])
def test_every_other_refused_record_keeps_its_exact_bytes(gap_engine, raw):
    assert base64.b64decode(_dead(gap_engine, raw)["raw"]["raw_payload_base64"]) == raw
