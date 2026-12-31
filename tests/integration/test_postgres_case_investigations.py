"""Migration 0028 on real PostgreSQL: triggers, limits under load, claims, takeovers and tenants."""

from __future__ import annotations

from collections import Counter

import pytest
from sqlalchemy import create_engine, func, insert, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.investigation import Experiment, InvestigationReason, RequestOutcome
from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.storage.case_investigations import (
    InvestigationLeaseLostError,
    InvestigationLimitError,
    InvestigationRequestError,
    close_request,
    finish_not_investigated,
    finish_with_verdict,
    investigations_of_execution,
    open_request,
    renew_lease,
)
from ai_eval_platform.storage.models import CaseInvestigation, InvestigationRequest

from tests.integration.postgres_support import fresh_database, requires_postgres
from tests.integration.test_postgres_limits_and_resolutions import _older_chain, migrated_url, pg, pg_url
from tests.integration.test_postgres_profiles_and_gaps import OLDER_ROWS, WORKERS, _race
from tests.storage.attempt_support import START, later
from tests.storage.investigation_support import (
    CASES,
    claim,
    control,
    create,
    seed_dataset_without_owner,
    seed_failed_runs,
)

pytestmark = requires_postgres

CONTROL, SAME, OTHER = Experiment.CONTROL_CASE, Experiment.SAME_CASE, Experiment.OTHER_VERSION
ALL_SIX = (CONTROL, SAME, SAME, SAME, OTHER, OTHER)
ROWS = {
    "case_investigations": "SELECT to_jsonb(t) FROM case_investigations t ORDER BY investigation_id",
    "investigation_requests": "SELECT to_jsonb(t) FROM investigation_requests t ORDER BY request_id",
}
SNAPSHOTS = [
    f"SELECT to_jsonb(t) FROM {table} t ORDER BY 1"
    for table in ("tenants", "agents", "agent_versions", "runs")
]


@pytest.fixture()
def db(pg):
    seed_failed_runs(pg)
    seed_failed_runs(pg, "t-2", runs=("run-z",))
    return pg


def _begun(engine, case="a", **changes):
    with Session(engine) as session:
        create(session, case, **changes)
        lease = claim(session)
        session.commit()
    return lease


def _asked(engine, lease, *experiments):
    with Session(engine) as session:
        for experiment in experiments:
            request = open_request(session, lease, experiment, started_at=START)
            close_request(session, lease, request.request_id, RequestOutcome.PASSED, ended_at=START)
        session.commit()


def _opened(engine, lease, experiment=CONTROL):
    with Session(engine) as session:
        request_id = open_request(session, lease, experiment, started_at=START).request_id
        session.commit()
    return request_id


def _finished(engine, lease):
    with Session(engine) as session:
        finish_with_verdict(session, lease, ended_at=later(1))
        session.commit()


def _stored(engine):
    with engine.connect() as connection:
        return [connection.execute(text(sql)).scalars().all() for sql in ROWS.values()]


def _refused(engine, statement, message):
    before = _stored(engine)
    with pytest.raises(DBAPIError, match=message), engine.begin() as connection:
        connection.execute(text(statement) if isinstance(statement, str) else statement)
    assert _stored(engine) == before


def test_the_chain_applies_from_empty_and_verifies():
    with fresh_database("ai_eval_h4b") as url:
        engine = create_engine(url, future=True)
        try:
            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            applied = runner.upgrade().applied_versions
            assert (len(applied), applied[-1]) == (29, "0028")
            assert runner.verify() == ()
            assert runner.upgrade().applied_versions == ()
        finally:
            engine.dispose()


def test_an_upgrade_from_0027_keeps_every_row(tmp_path):
    with fresh_database("ai_eval_h4b") as url:
        engine = create_engine(url, future=True)
        try:
            older = MigrationRunner(engine, directory=_older_chain(tmp_path, "0027"))
            assert older.upgrade().applied_versions[-1] == "0027"
            with engine.begin() as connection:
                for statement in OLDER_ROWS:
                    connection.execute(text(statement))
            with engine.connect() as connection:
                before = [connection.execute(text(sql)).scalars().all() for sql in SNAPSHOTS]
            assert all(before)
            runner = MigrationRunner(engine, directory=DEFAULT_MIGRATIONS_DIR)
            assert runner.upgrade().applied_versions == ("0028",)
            assert runner.verify() == ()
            with engine.connect() as connection:
                assert [connection.execute(text(sql)).scalars().all() for sql in SNAPSHOTS] == before
            assert _stored(engine) == [[], []]
        finally:
            engine.dispose()


@pytest.mark.parametrize("change", [
    "investigation_id = 'x'", "tenant_id = NULL", "execution_id = 'exec-t-2'", "run_id = 'run-b'",
    "case_id = 'case-b-t-1'", "dataset_version_id = 'dv-t-2'", "failing_version_id = 'av-t-2'",
    "other_version_id = NULL", "failing_version = 'OLD'", "control_kind = 'NONE'", "control_case_id = 'case-b-t-1'",
    "cases_asked = 9", "cases_answered = 1", "failure_code = 'CONNECTION_LOST'", "stop_reason = 'TIMEOUT'",
    "claimed_stop_code = 'CONTEXT_LIMIT'", "detail_code = 'NOT_JSON'", "steps_agree = TRUE",
    "created_at = created_at - interval '1 second'", "started_at = started_at + interval '1 second'",
])
def test_what_an_investigation_is_about_never_changes(db, change):
    _begun(db)
    _refused(db, f"UPDATE case_investigations SET {change}", "never changes")


def test_a_waiting_investigation_can_only_start(db):
    with Session(db) as session:
        create(session)
        session.commit()
    _refused(db, "UPDATE case_investigations SET lease_token = 1", "cannot go from WAITING")
    _refused(
        db,
        "UPDATE case_investigations SET state = 'NOT_INVESTIGATED', not_investigated_reason = 'RATE_LIMITED', "
        "ended_at = now()",
        "cannot go from WAITING",
    )


def test_a_running_investigation_never_waits_again_and_keeps_its_token(db):
    _begun(db)
    _refused(
        db, "UPDATE case_investigations SET state = 'WAITING', lease_owner = NULL, lease_expires_at = NULL",
        "cannot go from RUNNING",
    )
    _refused(db, "UPDATE case_investigations SET lease_token = 0", "needs a new token")
    _refused(db, "UPDATE case_investigations SET lease_owner = 'worker-2'", "needs a new token")


@pytest.mark.parametrize("change", [
    "state = state", "verdict_code = 'UNKNOWN'", "lease_token = 9", "ended_at = now()",
    "state = 'RUNNING', verdict_code = NULL, origin = NULL, ended_at = NULL, lease_owner = 'w', lease_expires_at = now()",
])
def test_a_finished_investigation_never_changes(db, change):
    _finished(db, _begun(db))
    _refused(db, f"UPDATE case_investigations SET {change}", "already finished")


def test_a_not_investigated_row_never_changes(db):
    lease = _begun(db)
    with Session(db) as session:
        finish_not_investigated(session, lease, InvestigationReason.JOB_LIMIT_REACHED, ended_at=later(1))
        session.commit()
    _refused(db, "UPDATE case_investigations SET not_investigated_reason = 'RATE_LIMITED'", "already finished")


def test_no_row_is_deleted(db):
    _opened(db, _begun(db))
    for table in ("investigation_requests", "case_investigations"):
        _refused(db, f"DELETE FROM {table}", "never deleted")


@pytest.mark.parametrize("change", [
    "request_id = 'x'", "tenant_id = NULL", "investigation_id = 'x'", "experiment = 'OTHER_VERSION'",
    "request_number = 2", "case_id = 'case-b-t-1'", "agent_version_id = 'other-t-1'",
    "started_at = started_at - interval '1 second'",
])
def test_closing_may_not_change_what_was_asked(db, change):
    _opened(db, _begun(db), SAME)
    _refused(
        db, f"UPDATE investigation_requests SET ended_at = now() + interval '1 day', outcome = 'PASSED', {change}",
        "only be closed",
    )


def test_a_request_changes_once_from_open_to_closed(db):
    _opened(db, _begun(db))
    _refused(db, "UPDATE investigation_requests SET experiment = experiment", "only be closed")
    with db.begin() as connection:
        connection.execute(text("UPDATE investigation_requests SET ended_at = started_at, outcome = 'NO_RESULT'"))
    for change in ("ended_at = NULL, outcome = NULL", "outcome = 'PASSED'", "outcome = outcome"):
        _refused(db, f"UPDATE investigation_requests SET {change}", "already closed")


def _direct_request(lease, **changes):
    values = {
        "request_id": "direct", "tenant_id": "t-1", "investigation_id": lease.investigation_id, "experiment": "SAME_CASE",
        "request_number": 1, "case_id": "case-a-t-1", "agent_version_id": "av-t-1", "started_at": START,
        "steps_agree": False,
    }
    return insert(InvestigationRequest).values(values | changes)


def test_direct_sql_cannot_add_to_an_ended_investigation_or_end_one_with_an_open_request(db):
    lease = _begun(db)
    _opened(db, lease)
    _refused(
        db,
        "UPDATE case_investigations SET state = 'FINISHED', verdict_code = 'UNKNOWN', origin = 'SAID', "
        "ended_at = started_at, lease_owner = NULL, lease_expires_at = NULL",
        "open request",
    )
    _refused(db, _direct_request(lease), "uq_investigation_requests_open")
    other = _begun(db, "b")
    _finished(db, other)
    _refused(db, _direct_request(other), "needs a running investigation")


def test_two_workers_never_exceed_six_requests_for_one_case(db):
    _asked(db, _begun(db), CONTROL, SAME, SAME, OTHER, OTHER)
    leases = [_begun(db, case, case_id="case-a-t-1") for case in ("b", "c")]

    def work(index):
        _opened(db, leases[index % 2], CONTROL)

    _results, errors = _race(work)
    with Session(db) as session:
        assert session.scalar(select(func.count()).select_from(InvestigationRequest)) == 6
    limits = [error.reason for error in errors if isinstance(error, InvestigationLimitError)]
    assert set(limits) == {InvestigationReason.CASE_LIMIT_REACHED}
    assert len(errors) == WORKERS - 1 == len(limits)


def test_two_workers_never_exceed_thirty_requests_for_one_job(db):
    for case in CASES[:4]:
        _asked(db, _begun(db, case), *ALL_SIX)
    _asked(db, _begun(db, "e"), *ALL_SIX[:5])
    leases = [_begun(db, case) for case in ("f", "g")]
    _results, errors = _race(lambda index: _opened(db, leases[index % 2]))
    with Session(db) as session:
        assert session.scalar(select(func.count()).select_from(InvestigationRequest)) == 30
    assert [error.reason for error in errors] == [InvestigationReason.JOB_LIMIT_REACHED] * (WORKERS - 1)


def test_one_investigation_never_has_two_open_requests(db):
    lease = _begun(db)
    _results, errors = _race(lambda _index: _opened(db, lease, SAME))
    assert Counter(map(type, errors)) == {InvestigationRequestError: WORKERS - 1}


def _claimed(engine, now=START):
    def work(index):
        with Session(engine) as session:
            lease = claim(session, f"worker-{index}", now)
            session.commit()
            return lease
    leases, errors = _race(work)
    assert errors == []
    return [lease for lease in leases if lease is not None]


def test_workers_claiming_at_the_same_time_get_different_investigations(db):
    with Session(db) as session:
        for case in CASES[:3]:
            create(session, case)
        session.commit()
    leases = _claimed(db)
    while (found := _claimed(db)):
        leases += found
    assert len(leases) == len({lease.investigation_id for lease in leases}) == 3


def test_a_claim_skips_a_row_another_worker_holds(db):
    with Session(db) as session:
        first = create(session, "a").investigation_id
        second = create(session, "b", created_at=later(1)).investigation_id
        session.commit()
    with Session(db) as one, Session(db) as two:
        two.execute(text("SET LOCAL lock_timeout = '2s'"))
        assert claim(one).investigation_id == first
        assert claim(two, "worker-2").investigation_id == second


def test_only_one_worker_takes_over_and_the_old_one_is_shut_out(db):
    old = _begun(db)
    request_id = _opened(db, old)
    (new,) = _claimed(db, later(60))
    assert new.token == 2
    with Session(db) as session:
        assert session.get(InvestigationRequest, request_id).outcome == "NO_RESULT"
        with pytest.raises(InvestigationLeaseLostError):
            close_request(session, old, request_id, RequestOutcome.PASSED, ended_at=later(61))
        with pytest.raises(InvestigationLeaseLostError):
            open_request(session, old, SAME, started_at=later(61))
        assert open_request(session, new, SAME, started_at=later(61)).request_number == 1


def test_a_renewed_lease_keeps_other_workers_out(db):
    lease = _begun(db)
    _opened(db, lease)
    with Session(db) as session:
        assert renew_lease(session, lease, lease_seconds=60, now=later(50)) == later(110)
        session.commit()
    assert _claimed(db, later(109)) == []
    (new,) = _claimed(db, later(110))
    assert new.token == 2
    with Session(db) as session, pytest.raises(InvestigationLeaseLostError):
        renew_lease(session, lease, lease_seconds=60, now=later(111))


def test_many_workers_creating_one_investigation_store_it_once(db):
    def work(_index):
        with Session(db) as session:
            found = create(session).investigation_id
            session.commit()
            return found

    found, errors = _race(work)
    assert errors == [] and len(found) == WORKERS and len(set(found)) == 1


@pytest.mark.parametrize("change", [
    {"execution_id": "exec-t-2"}, {"other_version_id": "other-t-2"}, {"run_id": "run-z"},
])
def test_a_parent_of_another_tenant_is_refused(db, change):
    with pytest.raises(DBAPIError, match="cross-tenant parent reference refused"), Session(db) as session:
        create(session, **change)
    assert _stored(db) == [[], []]


@pytest.mark.parametrize("change", [
    {"tenant_id": "t-2"}, {"agent_version_id": "av-t-2"},
])
def test_a_request_with_a_parent_of_another_tenant_is_refused(db, change):
    _refused(db, _direct_request(_begun(db), **change), "cross-tenant parent reference refused")


def test_a_tenants_job_with_a_dataset_without_an_owner_is_investigated(db):
    seed_dataset_without_owner(db)
    lease = _begun(db, case_id="case-a-free", control=control(case="case-control-free"))
    _asked(db, lease, *ALL_SIX)
    _finished(db, lease)
    with Session(db) as session:
        (row,) = investigations_of_execution(session, "exec-t-1", tenant_id="t-1")
        assert (row.state, row.tenant_id, row.dataset_version_id) == ("FINISHED", "t-1", "dv-free")
        assert session.scalar(select(func.count()).select_from(InvestigationRequest)) == 6


@pytest.mark.parametrize(("change", "message"), [
    ({"case_id": "no-such-case"}, "foreign key|cross-tenant parent reference refused"),
    (
        {"agent_version_id": "no-such-version"},
        "foreign key|cross-tenant parent reference refused|tenant-owned row cannot reference an unowned parent",
    ),
])
def test_a_request_needs_a_stored_case_and_version(db, change, message):
    lease = _begun(db)
    _refused(db, _direct_request(lease, **change), message)


def test_another_tenant_reads_nothing(db):
    _begun(db)
    with Session(db) as session:
        assert len(investigations_of_execution(session, "exec-t-1", tenant_id="t-1")) == 1
        assert investigations_of_execution(session, "exec-t-1", tenant_id="t-2") == []
        assert investigations_of_execution(session, "exec-t-1", tenant_id=None) == []
        assert session.scalar(select(func.count()).select_from(CaseInvestigation)) == 1
