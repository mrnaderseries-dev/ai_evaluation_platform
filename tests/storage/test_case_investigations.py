"""Investigations of failed cases: one per failed run, fenced by a lease, limited, and closed once."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, DetailCode
from ai_eval_platform.evaluation.investigation import (
    ControlKind,
    Experiment,
    ExperimentResult,
    FailingVersion,
    InvestigationReason,
    Knowledge,
    RequestOutcome,
    SeenFailure,
    StatementOrigin,
    VerdictCode,
)
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode, StopReason
from ai_eval_platform.storage import case_investigations
from ai_eval_platform.storage.case_investigations import (
    MAX_REQUESTS_PER_CASE,
    MAX_REQUESTS_PER_JOB,
    InvestigationClosedError,
    InvestigationLeaseLostError,
    InvestigationLimitError,
    InvestigationRequestError,
    close_request,
    finish_not_investigated,
    finish_with_verdict,
    investigations_of_execution,
    open_request,
    read_knowledge,
    renew_lease,
    requests_left,
)
from ai_eval_platform.storage.models import Base, CaseInvestigation, InvestigationRequest, Run
from ai_eval_platform.storage.repositories import EntityNotFoundError

from tests.storage.attempt_support import START, later
from tests.storage.investigation_support import (
    CASES,
    SERVER_ERROR,
    claim,
    control,
    create,
    seed_dataset_without_owner,
    seed_failed_runs,
)

CONTROL, SAME, OTHER = Experiment.CONTROL_CASE, Experiment.SAME_CASE, Experiment.OTHER_VERSION
PASSED, FAILED, LOST = RequestOutcome.PASSED, RequestOutcome.FAILED, RequestOutcome.NO_RESULT
SECRET = "sk-live-0123456789abcdef"
OWN_TABLES = {"case_investigations", "investigation_requests"}


@pytest.fixture()
def engine():
    opened = create_engine(
        "sqlite+pysqlite:///:memory:", future=True,
        connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(opened)
    seed_failed_runs(opened)
    yield opened
    opened.dispose()


@pytest.fixture()
def session(engine):
    with Session(engine, autoflush=False) as opened:
        yield opened


def ask(session, lease, experiment, outcome=PASSED, failure=None, at=START):
    request = open_request(session, lease, experiment, started_at=at)
    return close_request(session, lease, request.request_id, outcome, failure=failure, ended_at=at)


def ask_all(session, lease):
    for experiment, times in ((CONTROL, 1), (SAME, 3), (OTHER, 2)):
        for _ in range(times):
            ask(session, lease, experiment)


def begun(session, case="a", **changes):
    row = create(session, case, **changes)
    lease = claim(session)
    assert lease.investigation_id == row.investigation_id
    return lease


def stored(session, model=CaseInvestigation):
    session.flush()
    table = model.__table__
    return [dict(row) for row in session.execute(select(table).order_by(*table.primary_key)).mappings()]


def plain(moment: datetime):
    return moment.replace(tzinfo=None)


def test_a_new_investigation_waits_and_takes_owner_version_and_dataset_from_stored_rows(session):
    create(session)
    (row,) = stored(session)
    assert row.pop("investigation_id")
    assert row == {
        "tenant_id": "t-1", "execution_id": "exec-t-1", "run_id": "run-a", "case_id": "case-a-t-1",
        "dataset_version_id": "dv-t-1", "failing_version_id": "av-t-1", "other_version_id": "other-t-1",
        "failing_version": "NEW", "control_kind": "ANSWERED_BEFORE", "control_case_id": "case-control-t-1",
        "cases_asked": 3, "cases_answered": 2, "failure_code": "SERVER_ERROR", "stop_reason": "AGENT_ERROR",
        "claimed_stop_code": None, "detail_code": None, "steps_agree": False, "created_at": plain(START),
        "state": "WAITING", "not_investigated_reason": None, "verdict_code": None, "origin": None,
        "lease_owner": None, "lease_expires_at": None, "lease_token": 0, "started_at": None, "ended_at": None,
    }


def test_a_tenants_job_with_a_dataset_without_an_owner_is_investigated(session, engine):
    seed_dataset_without_owner(engine)
    lease = begun(session, case_id="case-a-free", control=control(case="case-control-free"))
    ask_all(session, lease)
    finish_with_verdict(session, lease, ended_at=later(1))
    (row,) = investigations_of_execution(session, "exec-t-1", tenant_id="t-1")
    assert (row.state, row.tenant_id, row.dataset_version_id) == ("FINISHED", "t-1", "dv-free")
    asked = stored(session, InvestigationRequest)
    assert {(item["tenant_id"], item["case_id"]) for item in asked} == {
        ("t-1", "case-a-free"), ("t-1", "case-control-free"),
    }


def test_a_second_call_for_the_same_run_changes_nothing(session):
    first = create(session)
    before = stored(session)
    second = create(session, failing_version=FailingVersion.OLD, other_version_id=None, created_at=later(9))
    assert second.investigation_id == first.investigation_id and stored(session) == before


def test_a_second_call_after_the_end_changes_nothing(session):
    finish_with_verdict(session, begun(session), ended_at=later(1))
    before = stored(session)
    assert create(session).state == "FINISHED"
    assert stored(session) == before and claim(session, now=later(999)) is None


def test_a_failure_not_worth_a_request_is_listed_and_never_claimed(session):
    create(session, original=replace(SERVER_ERROR, failure_code=AgentFailureCode.RATE_LIMITED))
    (row,) = stored(session)
    assert (row["state"], row["not_investigated_reason"]) == ("NOT_INVESTIGATED", "RATE_LIMITED")
    assert (row["ended_at"], row["started_at"], row["verdict_code"]) == (plain(START), None, None)
    assert claim(session) is None


@pytest.mark.parametrize("change", [
    {"case_id": "case-none"}, {"run_id": "run-none"},
])
def test_an_unknown_run_or_case_is_refused(session, change):
    with pytest.raises(EntityNotFoundError):
        create(session, **change)
    assert stored(session) == []


@pytest.mark.parametrize("change", [
    {"original": replace(SERVER_ERROR, failure_code=SECRET)},
    {"original": replace(SERVER_ERROR, stop_reason=SECRET)},
    {"original": replace(SERVER_ERROR, claimed_stop_code=SECRET)},
    {"original": replace(SERVER_ERROR, detail_code=SECRET)},
    {"original": replace(SERVER_ERROR, steps_agree=SECRET)},
    {"original": SECRET},
    {"failing_version": SECRET},
    {"control": control(kind=SECRET)},
    {"original": SeenFailure(stop_reason=StopReason.COMPLETED)},
    {"original": SeenFailure(stop_reason=StopReason.AGENT_REFUSED)},
    {"created_at": datetime(2026, 12, 30)},
])
def test_unknown_values_are_refused_and_appear_nowhere(session, change):
    with pytest.raises(ValueError) as refused:
        create(session, **change)
    assert SECRET not in str(refused.value) and stored(session) == []


def test_only_a_failed_run_of_this_job_is_investigated(session):
    session.execute(update(Run).where(Run.run_id == "run-a").values(status="completed"))
    session.execute(update(Run).where(Run.run_id == "run-b").values(metadata_json={"evaluation_execution_id": "other"}))
    for case in "ab":
        with pytest.raises(ValueError):
            create(session, case)
    assert stored(session) == []


@pytest.mark.parametrize("change", [
    {"control": control(kind=ControlKind.NONE)},
    {"control": control(case=None)},
    {"control": control(case="case-a-t-1")},
    {"control": control(answered=0)},
    {"control": control(kind=ControlKind.NOT_ASKED_BEFORE)},
    {"control": control(asked=1)},
    {"control": control(asked=0, answered=-1)},
    {"other_version_id": "av-t-1"},
])
def test_contradictory_facts_are_refused(session, change):
    with pytest.raises(IntegrityError):
        create(session, **change)


@pytest.mark.parametrize("given", [
    control(kind=ControlKind.NONE, case=None, asked=1, answered=0),
    control(kind=ControlKind.NOT_ASKED_BEFORE, answered=0),
])
def test_the_other_two_kinds_of_control_are_stored(session, given):
    row = create(session, control=given, other_version_id=None)
    assert (row.control_kind, row.control_case_id) == (given.kind.value, given.case_id)


def test_claims_go_oldest_first_and_a_live_lease_is_left_alone(session):
    newer, older = create(session, "b", created_at=later(2)), create(session, "a", created_at=later(1))
    first, second = claim(session, "worker-1", later(3)), claim(session, "worker-2", later(3))
    assert [first.investigation_id, second.investigation_id] == [older.investigation_id, newer.investigation_id]
    assert (first.owner, first.token) == ("worker-1", 1)
    assert claim(session, "worker-3", later(62)) is None
    row = stored_row(session, first)
    assert (row["state"], row["lease_owner"], row["lease_token"]) == ("RUNNING", "worker-1", 1)
    assert (row["lease_expires_at"], row["started_at"]) == (plain(later(63)), plain(later(3)))


def stored_row(session, lease):
    return next(row for row in stored(session) if row["investigation_id"] == lease.investigation_id)


@pytest.mark.parametrize("change", [{"owner": "  "}, {"owner": None}, {"seconds": 0}, {"now": datetime(2026, 1, 1)}])
def test_a_claim_needs_an_owner_a_length_and_a_time_zone(session, change):
    create(session)
    with pytest.raises(ValueError):
        claim(session, **change)


def test_postgres_skips_locked_rows_when_claiming_and_locks_the_job_before_counting():
    dialect = postgresql.dialect()
    claiming = str(case_investigations._claimable(START).compile(dialect=dialect))
    holding = str(case_investigations._job_lock("exec").compile(dialect=dialect))
    assert "FOR UPDATE SKIP LOCKED" in claiming
    assert "FROM plan_executions" in holding and holding.rstrip().endswith("FOR NO KEY UPDATE")


def test_a_request_is_stored_open_before_it_is_sent_with_the_right_case_and_version(session):
    lease = begun(session)
    for number, (experiment, case, version) in enumerate(
        [(CONTROL, "case-control-t-1", "av-t-1"), (SAME, "case-a-t-1", "av-t-1"), (OTHER, "case-a-t-1", "other-t-1")]
    ):
        request = open_request(session, lease, experiment, started_at=later(number))
        row = next(row for row in stored(session, InvestigationRequest) if row["request_id"] == request.request_id)
        assert (row["experiment"], row["request_number"]) == (experiment.value, 1)
        assert (row["case_id"], row["agent_version_id"], row["tenant_id"]) == (case, version, "t-1")
        assert row["started_at"] == plain(later(number))
        assert [row[name] for name in ("ended_at", "outcome", "failure_code", "stop_reason")] == [None] * 4
        close_request(session, lease, request.request_id, PASSED, ended_at=later(number))


def test_numbers_go_up_and_an_experiment_has_its_own_limit(session):
    lease = begun(session)
    assert [ask(session, lease, SAME).request_number for _ in range(3)] == [1, 2, 3]
    with pytest.raises(InvestigationRequestError):
        open_request(session, lease, SAME, started_at=START)
    assert len(stored(session, InvestigationRequest)) == 3


def test_a_second_request_waits_for_the_result_of_the_first(session):
    lease = begun(session)
    open_request(session, lease, CONTROL, started_at=START)
    with pytest.raises(InvestigationRequestError):
        open_request(session, lease, SAME, started_at=START)


def test_a_request_without_its_version_or_control_case_is_refused(session):
    lease = begun(
        session, other_version_id=None, control=control(kind=ControlKind.NONE, case=None, asked=1, answered=0)
    )
    for experiment in (CONTROL, OTHER, "SAME_CASE", SECRET):
        with pytest.raises((InvestigationRequestError, ValueError)) as refused:
            open_request(session, lease, experiment, started_at=START)
        assert SECRET not in str(refused.value)
    assert stored(session, InvestigationRequest) == []


def test_a_case_gets_six_requests_also_without_a_result(session):
    lease = begun(session)
    for experiment, times in ((CONTROL, 1), (SAME, 3), (OTHER, 2)):
        for _ in range(times):
            ask(session, lease, experiment, LOST)
    assert MAX_REQUESTS_PER_CASE == 6 and requests_left(session, lease.investigation_id) == 0
    with pytest.raises(InvestigationLimitError) as refused:
        open_request(session, lease, SAME, started_at=START)
    assert refused.value.reason is InvestigationReason.CASE_LIMIT_REACHED


def test_two_failed_runs_of_one_case_share_its_six_requests(session):
    first = begun(session)
    for experiment in (CONTROL, SAME, SAME, OTHER):
        ask(session, first, experiment)
    second = begun(session, "b", case_id="case-a-t-1")
    assert requests_left(session, second.investigation_id) == 2
    ask(session, second, CONTROL)
    ask(session, second, SAME)
    with pytest.raises(InvestigationLimitError) as refused:
        open_request(session, second, SAME, started_at=START)
    assert refused.value.reason is InvestigationReason.CASE_LIMIT_REACHED


def test_a_job_gets_thirty_requests_over_all_its_cases(session):
    for case in CASES[:5]:
        ask_all(session, begun(session, case))
    lease = begun(session, "f")
    assert MAX_REQUESTS_PER_JOB == 30 and requests_left(session, lease.investigation_id) == 0
    with pytest.raises(InvestigationLimitError) as refused:
        open_request(session, lease, CONTROL, started_at=START)
    assert refused.value.reason is InvestigationReason.JOB_LIMIT_REACHED
    assert len(stored(session, InvestigationRequest)) == 30


def test_another_job_has_its_own_limit(session, engine):
    for case in CASES[:5]:
        ask_all(session, begun(session, case))
    session.commit()
    seed_failed_runs(engine, "t-2", runs=("run-z",))
    lease = begun(session, "a", tenant_id="t-2", run_id="run-z")
    assert requests_left(session, lease.investigation_id) == 6
    ask(session, lease, CONTROL)


def test_a_request_is_closed_once(session):
    lease = begun(session)
    request = ask(session, lease, CONTROL, FAILED, SERVER_ERROR)
    before = stored(session, InvestigationRequest)
    with pytest.raises(InvestigationClosedError):
        close_request(session, lease, request.request_id, PASSED, ended_at=later(5))
    assert stored(session, InvestigationRequest) == before
    assert (before[0]["outcome"], before[0]["failure_code"], before[0]["stop_reason"]) == (
        "FAILED", "SERVER_ERROR", "AGENT_ERROR",
    )


def test_a_request_of_another_investigation_cannot_be_closed(session):
    first, second = begun(session), begun(session, "b")
    request = open_request(session, first, CONTROL, started_at=START)
    with pytest.raises(EntityNotFoundError):
        close_request(session, second, request.request_id, PASSED, ended_at=START)
    assert request.ended_at is None


@pytest.mark.parametrize(("outcome", "failure"), [
    (PASSED, SERVER_ERROR), (LOST, SERVER_ERROR), (FAILED, None), (FAILED, SeenFailure()), (SECRET, None),
    ("PASSED", None), (FAILED, SECRET), (FAILED, replace(SERVER_ERROR, failure_code=SECRET)),
    (FAILED, SeenFailure(stop_reason=StopReason.COMPLETED)),
])
def test_a_result_that_contradicts_itself_is_refused(session, outcome, failure):
    lease = begun(session)
    request = open_request(session, lease, CONTROL, started_at=START)
    with pytest.raises(ValueError) as refused:
        close_request(session, lease, request.request_id, outcome, failure=failure, ended_at=START)
    assert SECRET not in str(refused.value)
    assert stored(session, InvestigationRequest)[0]["ended_at"] is None


def test_a_clock_that_runs_behind_never_gives_an_end_before_the_start(session):
    lease = begun(session)
    ask_later = open_request(session, lease, CONTROL, started_at=later(5))
    close_request(session, lease, ask_later.request_id, PASSED, ended_at=later(1))
    finish_with_verdict(session, lease, ended_at=later(-9))
    assert stored(session, InvestigationRequest)[0]["ended_at"] == plain(later(5))
    assert stored(session)[0]["ended_at"] == plain(START)


def test_a_takeover_closes_the_open_request_and_shuts_out_the_old_worker(session):
    old = begun(session)
    ask(session, old, CONTROL)
    request = open_request(session, old, SAME, started_at=later(1))
    new = claim(session, "worker-2", later(60))
    assert (new.investigation_id, new.owner, new.token) == (old.investigation_id, "worker-2", 2)
    before = stored(session, InvestigationRequest)
    lost = next(row for row in before if row["request_id"] == request.request_id)
    assert (lost["outcome"], lost["ended_at"], lost["failure_code"]) == ("NO_RESULT", plain(later(60)), None)
    for late in (
        lambda: close_request(session, old, request.request_id, PASSED, ended_at=later(61)),
        lambda: open_request(session, old, SAME, started_at=later(61)),
        lambda: finish_with_verdict(session, old, ended_at=later(61)),
        lambda: finish_not_investigated(session, old, InvestigationReason.UNDECLARED_TOOL_USED, ended_at=later(61)),
    ):
        with pytest.raises(InvestigationLeaseLostError):
            late()
    assert stored(session, InvestigationRequest) == before and stored(session)[0]["state"] == "RUNNING"
    assert stored(session)[0]["started_at"] == plain(START)
    assert open_request(session, new, SAME, started_at=later(61)).request_number == 2


def test_the_same_owner_needs_the_new_token_too(session):
    old = begun(session)
    claim(session, now=later(60))
    with pytest.raises(InvestigationLeaseLostError):
        open_request(session, old, CONTROL, started_at=later(61))


def test_a_lapsed_lease_sends_nothing_but_still_stores_what_arrived(session):
    lease = begun(session)
    request = open_request(session, lease, CONTROL, started_at=later(59))
    close_request(session, lease, request.request_id, PASSED, ended_at=later(90))
    with pytest.raises(InvestigationLeaseLostError):
        open_request(session, lease, SAME, started_at=later(60))
    assert len(stored(session, InvestigationRequest)) == 1


def renew(session, lease, seconds=60, now=START):
    return renew_lease(session, lease, lease_seconds=seconds, now=now)


def test_a_renewed_lease_lasts_longer_and_changes_nothing_else(session):
    lease = begun(session)
    open_request(session, lease, CONTROL, started_at=START)
    (before,), asked = stored(session), stored(session, InvestigationRequest)
    assert renew(session, lease, now=later(50)) == later(110)
    assert stored(session) == [before | {"lease_expires_at": plain(later(110))}]
    assert stored(session, InvestigationRequest) == asked
    assert claim(session, "worker-2", later(109)) is None
    assert claim(session, "worker-2", later(110)).token == 2


def test_a_renewal_never_makes_a_lease_shorter(session):
    lease = begun(session)
    assert renew(session, lease, seconds=5) == later(60)
    assert stored(session)[0]["lease_expires_at"] == plain(later(60))


def test_a_lapsed_lease_is_renewed_while_nobody_took_over(session):
    lease = begun(session)
    assert renew(session, lease, now=later(70)) == later(130)
    assert open_request(session, lease, CONTROL, started_at=later(71)).request_number == 1


@pytest.mark.parametrize("change", [{"owner": "worker-2"}, {"token": 0}, {"token": 2}])
def test_only_the_same_owner_and_token_renew_a_lease(session, change):
    lease = begun(session)
    before = stored(session)
    with pytest.raises(InvestigationLeaseLostError):
        renew(session, replace(lease, **change), now=later(30))
    assert stored(session) == before


def test_after_a_takeover_the_old_lease_is_not_renewed(session):
    old = begun(session)
    new = claim(session, now=later(60))
    before = stored(session)
    with pytest.raises(InvestigationLeaseLostError):
        renew(session, old, now=later(61))
    assert stored(session) == before and renew(session, new, now=later(61)) == later(121)


def test_an_ended_or_unknown_investigation_has_no_lease_to_renew(session):
    lease = begun(session)
    finish_with_verdict(session, lease, ended_at=later(1))
    before = stored(session)
    with pytest.raises(InvestigationClosedError):
        renew(session, lease, now=later(2))
    with pytest.raises(EntityNotFoundError):
        renew(session, replace(lease, investigation_id="none"))
    assert stored(session) == before


@pytest.mark.parametrize("change", [{"seconds": 0}, {"seconds": -1}, {"now": datetime(2026, 1, 1)}])
def test_a_renewal_needs_a_length_and_a_time_zone(session, change):
    lease = begun(session)
    before = stored(session)
    with pytest.raises(ValueError):
        renew(session, lease, **change)
    assert stored(session) == before


def test_a_verdict_comes_from_the_stored_rows(session):
    lease = begun(session)
    ask(session, lease, CONTROL, FAILED, SERVER_ERROR)
    verdict = finish_with_verdict(session, lease, ended_at=later(7))
    assert (verdict.code, verdict.origin) == (VerdictCode.SUSPECT_ENVIRONMENT, StatementOrigin.OBSERVED)
    (row,) = stored(session)
    assert (row["state"], row["verdict_code"], row["origin"]) == ("FINISHED", "SUSPECT_ENVIRONMENT", "OBSERVED")
    assert (row["lease_owner"], row["lease_expires_at"], row["lease_token"]) == (None, None, 1)
    assert (row["ended_at"], row["not_investigated_reason"]) == (plain(later(7)), None)


def test_an_investigation_can_stop_with_a_reason(session):
    lease = begun(session)
    ask(session, lease, CONTROL)
    finish_not_investigated(session, lease, InvestigationReason.UNDECLARED_TOOL_USED, ended_at=later(7))
    (row,) = stored(session)
    assert (row["state"], row["not_investigated_reason"]) == ("NOT_INVESTIGATED", "UNDECLARED_TOOL_USED")
    assert (row["verdict_code"], row["origin"], row["lease_owner"]) == (None, None, None)


@pytest.mark.parametrize("reason", [InvestigationReason.CAN_BE_COMPARED, "RATE_LIMITED", SECRET, None])
def test_only_a_known_reason_against_it_ends_an_investigation(session, reason):
    lease = begun(session)
    with pytest.raises(ValueError) as refused:
        finish_not_investigated(session, lease, reason, ended_at=START)
    assert SECRET not in str(refused.value) and stored(session)[0]["state"] == "RUNNING"


@pytest.mark.parametrize("finish", [
    lambda session, lease: finish_with_verdict(session, lease, ended_at=later(1)),
    lambda session, lease: finish_not_investigated(
        session, lease, InvestigationReason.JOB_LIMIT_REACHED, ended_at=later(1)
    ),
])
def test_an_ended_investigation_never_changes_again(session, finish):
    lease = begun(session)
    ask(session, lease, CONTROL)
    finish(session, lease)
    before = stored(session), stored(session, InvestigationRequest)
    for again in (
        lambda: open_request(session, lease, SAME, started_at=later(2)),
        lambda: finish_with_verdict(session, lease, ended_at=later(2)),
        lambda: finish_not_investigated(session, lease, InvestigationReason.CASE_LIMIT_REACHED, ended_at=later(2)),
    ):
        with pytest.raises(InvestigationClosedError):
            again()
    assert claim(session, now=later(999)) is None
    assert (stored(session), stored(session, InvestigationRequest)) == before


def test_an_investigation_with_an_open_request_cannot_end(session):
    lease = begun(session)
    open_request(session, lease, CONTROL, started_at=START)
    for finish in (
        lambda: finish_with_verdict(session, lease, ended_at=later(1)),
        lambda: finish_not_investigated(session, lease, InvestigationReason.JOB_LIMIT_REACHED, ended_at=later(1)),
    ):
        with pytest.raises(InvestigationRequestError):
            finish()
    assert stored(session)[0]["state"] == "RUNNING"


def test_the_stored_rows_are_read_as_knowledge(session):
    claimed = SeenFailure(
        stop_reason=StopReason.AGENT_ERROR, claimed_stop_code=ClaimedStopCode.MODEL_UNAVAILABLE, steps_agree=True
    )
    unread = SeenFailure(AgentFailureCode.INVALID_RESPONSE, StopReason.INVALID_OUTPUT, detail_code=DetailCode.NOT_JSON)
    lease = begun(session, original=claimed, failing_version=FailingVersion.OLD)
    ask(session, lease, CONTROL)
    ask(session, lease, SAME, FAILED, claimed)
    ask(session, lease, SAME, FAILED, unread)
    open_request(session, lease, OTHER, started_at=START)
    assert read_knowledge(session, lease.investigation_id) == Knowledge(
        original=claimed, failing_version=FailingVersion.OLD, control_kind=ControlKind.ANSWERED_BEFORE,
        results=(
            ExperimentResult(CONTROL, PASSED), ExperimentResult(SAME, FAILED, claimed),
            ExperimentResult(SAME, FAILED, unread), ExperimentResult(OTHER, LOST),
        ),
    )


def test_an_unknown_investigation_is_refused_everywhere(session):
    ghost = replace(begun(session), investigation_id="none")
    for use in (
        lambda: read_knowledge(session, "none"), lambda: requests_left(session, "none"),
        lambda: open_request(session, ghost, CONTROL, started_at=START),
        lambda: finish_with_verdict(session, ghost, ended_at=START),
    ):
        with pytest.raises(EntityNotFoundError):
            use()


def test_a_tenant_reads_only_its_own_investigations_of_a_job(session):
    create(session, "b", created_at=later(1))
    create(session, "a")
    found = investigations_of_execution(session, "exec-t-1", tenant_id="t-1")
    assert [row.run_id for row in found] == ["run-a", "run-b"]
    assert investigations_of_execution(session, "exec-t-1", tenant_id="t-2") == []
    assert investigations_of_execution(session, "exec-t-1", tenant_id=None) == []
    assert investigations_of_execution(session, "exec-none", tenant_id="t-1") == []


def test_nothing_is_committed_and_no_other_table_changes(session, engine):
    def others():
        return {
            name: sorted(map(repr, session.execute(select(table))))
            for name, table in Base.metadata.tables.items() if name not in OWN_TABLES
        }

    before = others()
    lease = begun(session)
    ask_all(session, lease)
    finish_with_verdict(session, lease, ended_at=later(1))
    assert others() == before
    session.rollback()
    assert session.scalar(select(func.count()).select_from(CaseInvestigation)) == 0


@pytest.mark.parametrize("use", [
    lambda session, _lease: create(session, "b"),
    lambda session, _lease: claim(session),
    lambda session, lease: open_request(session, lease, CONTROL, started_at=START),
    lambda session, lease: renew_lease(session, lease, lease_seconds=60, now=START),
    lambda session, lease: finish_with_verdict(session, lease, ended_at=START),
    lambda session, _lease: investigations_of_execution(session, "exec-t-1", tenant_id="t-1"),
])
def test_a_storage_error_is_never_hidden(session, use):
    lease = begun(session)
    session.execute(text("DROP TABLE investigation_requests"))
    session.execute(text("DROP TABLE case_investigations"))
    with pytest.raises(OperationalError):
        use(session, lease)
