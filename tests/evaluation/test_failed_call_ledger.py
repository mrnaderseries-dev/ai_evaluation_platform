"""One ledger entry for each run in which a request to the agent failed, also when a later request succeeded."""

from __future__ import annotations


import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.run_lifecycle import close_lost_runs
from ai_eval_platform.storage.coverage_gaps import GapKind, GapOccurrence, record_with_run
from ai_eval_platform.storage.models import CoverageGapOccurrence, Run

from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.evaluation.test_run_attempts import (  # noqa: F401
    GOOD,
    NOW,
    _refuse_inserts,
    ask,
    asked,
    body,
    engine,
    harmless,
    plan,
    runs,
    seeded,
    session_factory,
)

KIND = "AGENT_CALL_FAILED"
BROKEN = body(content="4", events=[{}])


def entries(session_factory, kind=KIND):
    with session_factory() as session:
        return list(session.scalars(select(CoverageGapOccurrence).where(CoverageGapOccurrence.kind == kind)))


@pytest.mark.parametrize(("replies", "status", "code"), [
    ((answer(503), GOOD), "completed", "SERVICE_UNAVAILABLE"),
    ((answer(503), answer(500)), "failed", "SERVICE_UNAVAILABLE"),
    ((answer(401),), "failed", "AUTH_REJECTED"),
    ((answer(200, b"<html>"),), "failed", "INVALID_RESPONSE"),
    ((answer(503), body(content="", stop_reason="STEP_LIMIT")), "failed", "SERVICE_UNAVAILABLE"),
    ((answer(503), body(content="", events=[], stop_reason="STEP_LIMIT")), "failed", "SERVICE_UNAVAILABLE"),
    ((body(content="", stop_reason="STEP_LIMIT", claimed_stop_code="MODEL_UNAVAILABLE"),), "failed", "INVALID_RESPONSE"),
])
def test_the_first_failure_of_a_run_is_one_entry(session_factory, plan, harmless, replies, status, code):
    asked(session_factory, plan, *replies)
    (entry,) = entries(session_factory)
    (run,) = [run for run in runs(session_factory) if run.run_id == entry.run_id]
    assert (entry.code, entry.stage, run.status) == (code, "execution", status)
    assert (entry.agent_version_id, entry.tenant_id) == (run.agent_version_id, run.tenant_id)
    assert len(entry.source_key) == 64 and entry.source_key != run.run_id


@pytest.mark.parametrize("replies", [
    (GOOD,),
    (body(content="", stop_reason="STEP_LIMIT"),),
    (body(content="", events=[], stop_reason="STEP_LIMIT"),),
    (body(content="", claimed_stop_code="TOOL_UNAVAILABLE"),),
])
def test_a_run_whose_requests_were_all_answered_has_no_entry(session_factory, plan, replies):
    asked(session_factory, plan, *replies)
    assert entries(session_factory) == []


@pytest.mark.parametrize(("refused", "status"), [
    (BROKEN, "failed"), (body(content="4", claimed_stop_code="NO_SUCH_CODE"), "failed"),
    (body(content="", events=[{}], stop_reason="STEP_LIMIT"), "failed"),
])
def test_a_failed_request_before_a_refused_event_keeps_its_own_entry(session_factory, plan, harmless, refused, status):
    asked(session_factory, plan, answer(503), refused)
    (failed,), (event,) = entries(session_factory), entries(session_factory, "EVENT_REFUSED")
    assert (failed.code, failed.run_id) == ("SERVICE_UNAVAILABLE", event.run_id)
    assert {run.status for run in runs(session_factory)} == {status}


def test_an_event_refused_another_way_hides_no_failed_request(session_factory, plan):
    def refuse_elsewhere(_request):
        with session_factory() as session:
            run = session.scalar(select(Run).where(Run.status == "running"))
            record_with_run(session, run, [
                GapOccurrence(kind=GapKind.EVENT_REFUSED, code="PARENT_NOT_FOUND", stage="storage", source_key="elsewhere")
            ])
        return answer(401)

    asked(session_factory, plan, refuse_elsewhere)
    assert [entry.code for entry in entries(session_factory)] == ["AUTH_REJECTED"]
    assert len(entries(session_factory, "EVENT_REFUSED")) == 1


@pytest.mark.parametrize("replies", [
    (BROKEN,), (body(content="4", claimed_stop_code="NO_SUCH_CODE"),), (body(content="4", claimed_stop_code=7),),
    (body(content="", events=[{}], stop_reason="STEP_LIMIT"),),
])
def test_a_refused_event_is_not_reported_twice(session_factory, plan, replies):
    asked(session_factory, plan, *replies)
    assert entries(session_factory) == []
    assert len(entries(session_factory, "EVENT_REFUSED")) == 1


@pytest.mark.parametrize(("first", "code"), [((), "WORKER_LOST"), ((answer(503),), "SERVICE_UNAVAILABLE")])
def test_a_lost_worker_is_one_entry(session_factory, plan, harmless, first, code):
    def take_over(_request):
        with session_factory() as session:
            assert len(close_lost_runs(session, ["exec-1"], now=NOW)) == 1
            assert close_lost_runs(session, ["exec-1"], now=NOW) == ()
        return GOOD

    asked(session_factory, plan, *first, take_over)
    assert [entry.code for entry in entries(session_factory)] == [code]


def test_a_repeated_job_with_a_new_failure_is_a_second_entry(session_factory, plan):
    with serving(answer(401), answer(404)) as (url, _seen):
        for _job in range(2):
            ask(session_factory, plan, invoker(url))
    found = entries(session_factory)
    assert sorted(entry.code for entry in found) == ["AUTH_REJECTED", "ENDPOINT_NOT_FOUND"]
    assert len({entry.run_id for entry in found}) == len({entry.source_key for entry in found}) == 2


@pytest.mark.parametrize("replies", [(answer(503), GOOD), (answer(401),)])
def test_a_ledger_that_cannot_be_written_changes_nothing_about_the_run(session_factory, plan, harmless, replies, caplog):
    _refuse_inserts(session_factory, "coverage_gap_occurrences", f"NEW.kind = '{KIND}'")
    error, _found = asked(session_factory, plan, *replies)
    assert entries(session_factory) == []
    assert "coverage gap could not be recorded" in caplog.text and "ZEBRA" not in caplog.text
    statuses = {(run.status, run.final_answer) for run in runs(session_factory)}
    assert statuses == ({("completed", "4")} if error is None else {("failed", None)})
    assert (error is None) is (GOOD in replies)
