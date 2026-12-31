"""Migration 0027 on real PostgreSQL: close once, one number for one worker, and no foreign parent."""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import create_engine, insert, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.agent_call_attempts import (
    WORKER_LOST,
    AttemptAlreadyClosedError,
    AttemptCause,
    AttemptResult,
    attempts_of_execution,
    close_attempt,
    close_lost_attempts,
)
from ai_eval_platform.storage.models import AgentCallAttempt

from tests.integration.postgres_support import fresh_database, requires_postgres
from tests.integration.test_postgres_limits_and_resolutions import _older_chain, migrated_url, pg, pg_url
from tests.integration.test_postgres_profiles_and_gaps import OLDER_ROWS, WORKERS, _race
from tests.storage.attempt_support import START, begin, later, seed_execution

pytestmark = requires_postgres

OLD_KINDS = (
    "EVENT_REFUSED", "EVENT_UNREGISTERED", "FIELD_MISSING", "NOT_OBSERVABLE", "RUN_INCOMPLETE",
    "EVALUATION_REFUSED", "RUN_CONTRADICTORY", "UNEXPLAINED_FAILURE", "TOOL_UNDECLARED", "TOTALS_MISMATCH",
)
ADD_GAP = text(
    "INSERT INTO coverage_gap_occurrences (gap_id, tenant_id, kind, code, stage, agent_version_id, run_id, "
    "occurred_at, source_key) VALUES (:kind, 't-1', :kind, 'CODE', 'execution', 'av-t-1', 'run-1', now(), 'k')"
)
ADD_RESOLUTION = text(
    "INSERT INTO coverage_gap_resolutions (resolution_id, tenant_id, agent_version_id, kind, code, resolution, "
    "reason, resolved_by, resolved_at) VALUES (:kind, 't-1', 'av-t-1', :kind, 'CODE', 'NOT_NOW', 'r', 'owner', now())"
)
GAP_ROWS = (
    "SELECT to_jsonb(t) FROM coverage_gap_occurrences t ORDER BY gap_id",
    "SELECT to_jsonb(t) FROM coverage_gap_resolutions t ORDER BY resolution_id",
)


@pytest.fixture()
def db(pg):
    seed_execution(pg)
    seed_execution(pg, "run-9", tenant_id="t-2")
    return pg


def _opened(engine, *place):
    with Session(engine) as session:
        attempt_id = begin(session, *place).attempt_id
        session.commit()
    return attempt_id


def _closed(engine, attempt_id, code="SERVER_ERROR"):
    with Session(engine) as session:
        close_attempt(session, attempt_id, AttemptResult(failure_code=code), ended_at=later(1))
        session.commit()


def _stored(engine):
    with engine.connect() as connection:
        return connection.execute(text("SELECT to_jsonb(t) FROM agent_call_attempts t ORDER BY attempt_id")).scalars().all()


def test_the_chain_applies_from_empty_and_verifies():
    with fresh_database("ai_eval_h2a") as url:
        engine = create_engine(url, future=True)
        try:
            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            applied = runner.upgrade().applied_versions
            assert (len(applied), applied[-1]) == (29, "0028")
            assert runner.verify() == ()
            assert runner.upgrade().applied_versions == ()
        finally:
            engine.dispose()


def test_an_upgrade_from_0026_keeps_every_gap_row_and_allows_the_new_kind(tmp_path):
    with fresh_database("ai_eval_h2a") as url:
        engine = create_engine(url, future=True)
        try:
            older = MigrationRunner(engine, directory=_older_chain(tmp_path, "0026"))
            assert older.upgrade().applied_versions[-1] == "0026"
            with engine.begin() as connection:
                for statement in OLDER_ROWS:
                    connection.execute(text(statement))
                for kind in OLD_KINDS:
                    connection.execute(ADD_GAP, {"kind": kind})
                    connection.execute(ADD_RESOLUTION, {"kind": kind})
            for statement in (ADD_GAP, ADD_RESOLUTION):
                with pytest.raises(DBAPIError, match="_kind"), engine.begin() as connection:
                    connection.execute(statement, {"kind": "AGENT_CALL_FAILED"})
            with engine.connect() as connection:
                before = [connection.execute(text(sql)).scalars().all() for sql in GAP_ROWS]
            assert [len(rows) for rows in before] == [len(OLD_KINDS)] * 2

            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            assert runner.upgrade().applied_versions == ("0027", "0028")
            assert runner.verify() == ()
            with engine.connect() as connection:
                assert [connection.execute(text(sql)).scalars().all() for sql in GAP_ROWS] == before
            for statement in (ADD_GAP, ADD_RESOLUTION):
                with engine.begin() as connection:
                    connection.execute(statement, {"kind": "AGENT_CALL_FAILED"})
                with pytest.raises(DBAPIError, match="_kind"), engine.begin() as connection:
                    connection.execute(statement, {"kind": "SOMETHING_ELSE"})
        finally:
            engine.dispose()


@pytest.mark.parametrize("change", [
    "attempt_id = 'x'", "tenant_id = NULL", "execution_id = 'exec-t-2'", "case_id = 'case-b-t-1'",
    "agent_version_id = 'av-t-2'", "run_id = 'run-2'", "attempt_number = 7", "cause = 'PERSON'",
    "started_at = started_at - interval '1 second'",
])
def test_closing_may_not_change_who_when_or_why(db, change):
    _opened(db)
    before = _stored(db)
    with pytest.raises(DBAPIError, match="only be closed"), db.begin() as connection:
        connection.execute(text(f"UPDATE agent_call_attempts SET ended_at = now() + interval '1 day', {change}"))
    assert _stored(db) == before


def test_an_open_row_can_only_be_closed(db):
    _opened(db)
    before = _stored(db)
    for change in ("cause = cause", "ended_at = NULL", "failure_code = 'SERVER_ERROR'"):
        with pytest.raises(DBAPIError, match="only be closed"), db.begin() as connection:
            connection.execute(text(f"UPDATE agent_call_attempts SET {change}"))
    assert _stored(db) == before
    with db.begin() as connection:
        connection.execute(text("UPDATE agent_call_attempts SET ended_at = started_at, http_status = 200"))


def test_a_closed_row_never_changes_and_no_row_is_deleted(db):
    _closed(db, _opened(db))
    before = _stored(db)
    for change in ("ended_at = NULL", "failure_code = NULL", "http_status = 500", "cause = cause", "ended_at = now()"):
        with pytest.raises(DBAPIError, match="already closed"), db.begin() as connection:
            connection.execute(text(f"UPDATE agent_call_attempts SET {change}"))
    _opened(db, "run-1", "b")
    for case in ("a", "b"):
        with pytest.raises(DBAPIError, match="never deleted"), db.begin() as connection:
            connection.execute(text("DELETE FROM agent_call_attempts WHERE case_id = :case"), {"case": f"case-{case}-t-1"})
    assert len(_stored(db)) == len(before) + 1


def test_many_workers_opening_one_case_get_different_numbers(db):
    def work(_index):
        with Session(db) as session:
            number = begin(session, cause=AttemptCause.JOB).attempt_number
            session.commit()
            return number

    numbers, errors = _race(work)
    assert errors == []
    assert sorted(numbers) == list(range(1, WORKERS + 1))


def _wait_until_blocked(engine):
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        with engine.connect() as connection:
            if connection.execute(waiting).scalar_one():
                return
        time.sleep(0.02)
    raise AssertionError("the second worker never waited for the first")


@pytest.mark.parametrize(("finish", "expected"), [("commit", 2), ("rollback", 1)])
def test_a_second_worker_waits_for_the_first_and_then_takes_the_next_free_number(db, finish, expected):
    numbers = []

    def second():
        with Session(db) as session:
            numbers.append(begin(session, "run-2", "a", AttemptCause.RECLAIM).attempt_number)
            session.commit()

    with Session(db) as first:
        assert begin(first).attempt_number == 1
        thread = threading.Thread(target=second)
        thread.start()
        try:
            _wait_until_blocked(db)
        finally:
            getattr(first, finish)()
            thread.join(30)
    assert numbers == [expected]


def test_many_workers_closing_one_attempt_close_it_once(db):
    attempt_id = _opened(db)
    _results, errors = _race(lambda _index: _closed(db, attempt_id))
    assert [type(error) for error in errors] == [AttemptAlreadyClosedError] * (WORKERS - 1)


def test_a_lost_worker_closes_only_the_open_rows_of_its_run(db):
    _closed(db, _opened(db))
    _opened(db, "run-1", "a", AttemptCause.HTTP)
    _opened(db, "run-2", "b")
    with Session(db) as session:
        assert close_lost_attempts(session, "run-1", found_at=later(5)) == 1
        session.commit()
        found = attempts_of_execution(session, "exec-t-1", tenant_id="t-1")
        assert [(row.run_id, row.failure_code, row.ended_at) for row in found] == [
            ("run-1", "SERVER_ERROR", later(1)), ("run-1", WORKER_LOST, later(5)), ("run-2", None, None),
        ]


@pytest.mark.parametrize("foreign", [
    {"run_id": "run-9"}, {"execution_id": "exec-t-2"}, {"agent_version_id": "av-t-2"}, {"tenant_id": "t-2"},
])
def test_a_row_with_a_parent_of_another_tenant_is_refused(db, foreign):
    values = {
        "attempt_id": "x", "tenant_id": "t-1", "execution_id": "exec-t-1", "case_id": "case-a-t-1",
        "agent_version_id": "av-t-1", "run_id": "run-1", "attempt_number": 1, "cause": "FIRST", "started_at": START,
    }
    with pytest.raises(DBAPIError, match="cross-tenant parent reference refused"), db.begin() as connection:
        connection.execute(insert(AgentCallAttempt).values(values | foreign))
    with db.begin() as connection:
        connection.execute(insert(AgentCallAttempt).values(values))


def test_another_tenant_reads_nothing(db):
    _opened(db)
    with Session(db) as session:
        assert len(attempts_of_execution(session, "exec-t-1", tenant_id="t-1")) == 1
        assert attempts_of_execution(session, "exec-t-1", tenant_id="t-2") == []
        assert attempts_of_execution(session, "exec-t-1", unowned=True) == []


def test_an_unknown_parent_raises_and_stores_nothing(db):
    with pytest.raises(DBAPIError), Session(db) as session:
        begin(session, "run-1", "no-such-case")
    assert _stored(db) == []
