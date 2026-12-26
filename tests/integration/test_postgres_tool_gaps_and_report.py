from __future__ import annotations

import os
import subprocess
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.entrypoints.gap_report import _read
from ai_eval_platform.storage.models import Event, Run

from tests.ingestion.gap_support import gaps, seed, store
from tests.integration.test_postgres_input_privacy import requires_postgres, sessions
from tests.storage.test_tool_undeclared import CODE, KIND, called, completed, profile

pytestmark = requires_postgres


def _command(url, *arguments):
    return subprocess.run(
        [sys.executable, "-m", "ai_eval_platform.entrypoints.gap_report", *arguments],
        env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True, timeout=120,
    )


def test_the_gap_and_the_report_on_postgres(sessions):
    engine = sessions.engine
    seed(engine, "run-1", "run-2")
    seed(engine, "run-3", tenant_id="t-2")
    store(engine, called("z", "other", run_id="run-2"))
    assert gaps(engine, KIND) == []
    profile(engine, "search")
    profile(engine, "search", agent_version="av-t-2")
    store(engine, called("a", "other"), completed("b", "other", call_id="a"), called("c", "zqx7marker", number=3),
          called("d", "search", number=4), called("e", "other", run_id="run-3"))
    assert sorted((row.run_id, row.code, row.tenant_id) for row in gaps(engine, KIND)) == [
        ("run-1", CODE, "t-1"), ("run-1", CODE, "t-1"), ("run-3", CODE, "t-2"),
    ]

    shown = _command(sessions.url, "--tenant-id", "t-1")
    assert shown.returncode == 0, shown.stderr
    (line,) = [item.split("\t") for item in shown.stdout.splitlines()[1:] if item.startswith(KIND)]
    assert (line[:3], line[5:]) == ([KIND, CODE, "2"], ["run-1", "OPEN"])
    assert "run-3" not in shown.stdout and "zqx7marker" not in shown.stdout
    assert _command(sessions.url, "--tenant-id", "nobody").returncode == 1


def test_a_locked_ledger_keeps_the_event_and_the_run(sessions):
    engine = sessions.engine
    seed(engine, "run-1")
    profile(engine)
    blocker = engine.connect()
    try:
        blocker.execute(text("LOCK TABLE coverage_gap_occurrences IN ACCESS EXCLUSIVE MODE"))
        store(engine, called("a", "other"))
    finally:
        blocker.rollback()
        blocker.close()
    with Session(engine) as session:
        assert session.get(Event, "a") is not None and session.get(Run, "run-1").status == "running"
    assert gaps(engine, KIND) == []


def test_the_report_transaction_cannot_write(sessions):
    seed(sessions.engine, "run-1")
    with pytest.raises(DBAPIError, match="read-only transaction"):
        with sessions() as session:
            assert _read(session, "t-1", 5).rows == ()
            session.execute(text("UPDATE runs SET status = 'x'"))
