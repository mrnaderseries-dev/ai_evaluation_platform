from __future__ import annotations

import os
import subprocess
import sys

import pytest
from sqlalchemy import select, text

from ai_eval_platform.ingestion.event_validator import EventValidator
from ai_eval_platform.schemas.events.lifecycle_events import input_sha256
from ai_eval_platform.storage.event_identity import EventIdentityConflictError
from ai_eval_platform.storage.models import Event, Run
from ai_eval_platform.storage.repositories import EventRepository

from tests.ingestion.gap_support import document, encoded, seed
from tests.integration.test_postgres_input_privacy import requires_postgres, sessions
from tests.release.privacy_support import CASE_PLACE, MARKER, ToolInvoker, places, run_release, seed_marked
from tests.release.semantics4_support import plan4, rules4
from tests.storage.test_input_retention import UNTOUCHED, rows

pytestmark = requires_postgres


def _command(url, *arguments):
    return subprocess.run(
        [sys.executable, "-m", "ai_eval_platform.entrypoints.input_retention", *arguments],
        env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True, timeout=120,
    )


def _age(sessions, days):
    with sessions() as session:
        session.execute(text(f"UPDATE runs SET created_at = now() - interval '{days} days'"))
        session.execute(text(f"UPDATE events SET recorded_at = now() - interval '{days} days'"))


def test_the_command_on_postgres(sessions):
    seed_marked(sessions, "SYNTHETIC")
    run_release(sessions, plan4(), rules4(), ToolInvoker())
    _age(sessions, 40)
    untouched, before = rows(sessions, *UNTOUCHED), rows(sessions, Run, Event)

    refused = _command(sessions.url, "--apply")
    assert refused.returncode == 2 and "--older-than-days" in refused.stderr
    dry = _command(sessions.url, "--older-than-days", "30")
    assert (dry.returncode, dry.stdout.strip()) == (
        0, "dry run, nothing changed: older_than_days=30 runs=16 run_started_events=16",
    )
    young = _command(sessions.url, "--older-than-days", "41", "--apply")
    assert "runs=0 run_started_events=0" in young.stdout
    assert rows(sessions, Run, Event) == before

    done = _command(sessions.url, "--older-than-days", "30", "--apply")
    assert (done.returncode, done.stdout.strip()) == (0, "removed: older_than_days=30 runs=16 run_started_events=16")
    assert set(places(sessions.engine)) == {CASE_PLACE}
    assert rows(sessions, *UNTOUCHED) == untouched
    with sessions() as session:
        hashes = [event.payload["input_sha256"] for event in session.scalars(
            select(Event).where(Event.event_type == "run_started"))]
    assert len(hashes) == 16 and all(len(value) == 64 for value in hashes)
    assert MARKER not in "".join(item.stdout + item.stderr for item in (refused, dry, young, done))


def test_a_replay_after_the_removal_is_refused_and_does_not_bring_the_text_back(sessions):
    seed(sessions.engine, "run-1")
    item = document(
        "s-1", "run_started",
        {"input_text": MARKER, "input_sha256": input_sha256(MARKER), "input_data_class": "PUBLIC"},
        producer_id="adapter", sequence_number=1,
    )
    event = EventValidator().validate(encoded(item)).event
    with sessions() as session:
        assert EventRepository(session).insert_from_envelope(event) == 1
    _age(sessions, 40)
    assert _command(sessions.url, "--older-than-days", "30", "--apply").returncode == 0
    with pytest.raises(EventIdentityConflictError, match="payload"):
        with sessions() as session:
            EventRepository(session).insert_from_envelope(event)
    assert places(sessions.engine) == {}
