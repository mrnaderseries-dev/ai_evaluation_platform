"""One rule decides whether a question is asked again, inside a call and in a repeated job."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from ai_eval_platform.evaluation import question_repeats
from ai_eval_platform.schemas.events.lifecycle_events import ClaimedStopCode
from ai_eval_platform.storage.models import AgentVersion

from tests.evaluation.test_agent_failure_codes import SILENT, answer
from tests.evaluation.test_run_attempts import _refuse_inserts
from tests.worker.kept_answer_support import NEW, OLD, CountingAgent, begin, says, times
from tests.worker.repeat_support import (
    BROKEN_IN_THE_MIDDLE,
    BUSY,
    NOTHING_KNOWN,
    READ_ONLY,
    always,
    closed_port,
    declare,
    job_of,
    one_pass,
    play,
    requests_of,
)
from tests.worker.test_kept_answers import empty_database, new_database  # noqa: F401

WHAT_TO_DECLARE = "Declare a profile for this version"


@pytest.fixture()
def factory(new_database):  # noqa: F811
    return new_database(profile=False)


@pytest.fixture()
def harmless(factory):
    declare(factory)
    return factory


def test_one_503_is_repeated_inside_the_call(harmless):
    execution_id, agent = begin(harmless), CountingAgent({(OLD, 3, 1): BUSY})
    play(harmless, agent)
    assert agent.times == times(old_3=2)
    assert job_of(harmless, execution_id).state == ("completed", 0)


def test_the_third_request_is_left_to_the_repeated_job(harmless):
    execution_id, agent = begin(harmless), CountingAgent({(OLD, 3, 1): BUSY, (OLD, 3, 2): BUSY})
    play(harmless, agent, passes=1)
    assert agent.times[(OLD, 3)] == 2
    assert job_of(harmless, execution_id).state == ("retry_pending", 1)
    play(harmless, agent, first_hour=1)
    assert agent.times == times(old_3=3)
    assert job_of(harmless, execution_id).state == ("completed", 1)
    assert [row[0] for row in requests_of(harmless)] == ["FIRST", "HTTP", "JOB"]


@pytest.mark.parametrize(("reply", "code", "status"), [
    (BUSY, "SERVICE_UNAVAILABLE", 503),
    (answer(500), "SERVER_ERROR", 500),
    (answer(429), "RATE_LIMITED", 429),
    (BROKEN_IN_THE_MIDDLE, "CONNECTION_LOST", 200),
    (b"", "CONNECTION_LOST", None),
], ids=["503", "500", "429", "broken in the middle", "closed without an answer"])
def test_a_failure_that_never_passes_is_asked_three_times(harmless, reply, code, status):
    execution_id, agent = begin(harmless), CountingAgent(always(reply))
    play(harmless, agent)
    assert agent.times == {(OLD, 1): 1, (OLD, 2): 1, (OLD, 3): 3}
    job = job_of(harmless, execution_id)
    assert job.state == ("failed", 2)
    shown = f"{code}, HTTP {status}" if status else code
    assert job.message.endswith(f"Not repeated: LIMIT_REACHED. First failure: {shown}.")
    assert requests_of(harmless) == [(cause, code, status, "MAYBE") for cause in ("FIRST", "HTTP", "JOB")]


def test_the_limit_holds_when_each_call_sends_one_request(harmless):
    execution_id, agent = begin(harmless), CountingAgent(always(BUSY))
    play(harmless, agent, max_attempts=1)
    assert agent.times[(OLD, 3)] == 3
    assert job_of(harmless, execution_id).state == ("failed", 3)


@pytest.mark.parametrize("profile", [READ_ONLY, None], ids=["harmless", "no profile"])
def test_a_connection_that_never_reached_the_agent_is_repeated(factory, profile):
    if profile:
        declare(factory, **profile)
    execution_id = begin(factory)
    one_pass(factory, closed_port())
    assert requests_of(factory, case_id="case-001") == [
        ("FIRST", "CONNECTION_FAILED", None, "NO"), ("HTTP", "CONNECTION_FAILED", None, "NO")
    ]
    assert job_of(factory, execution_id).state == ("retry_pending", 1)
    agent = CountingAgent()
    play(factory, agent, first_hour=1)
    assert agent.times == times()
    assert job_of(factory, execution_id).state == ("completed", 1)


def test_an_agent_that_is_never_reached_stops_the_job_after_three_requests(factory):
    execution_id = begin(factory)
    for hour in range(4):
        one_pass(factory, closed_port(), hour)
    assert len(requests_of(factory, case_id="case-001")) == 3
    job = job_of(factory, execution_id)
    assert job.state == ("failed", 2) and "Not repeated: LIMIT_REACHED." in job.message


def _asked_once_and_told_what_to_declare(factory, execution_id, agent, status=503):
    assert agent.times[(OLD, 3)] == 1
    job = job_of(factory, execution_id)
    assert job.state == ("failed", 1)
    assert f"HTTP {status} on attempt 1" in job.message
    assert "Not repeated: NOT_PROVEN_HARMLESS." in job.message and WHAT_TO_DECLARE in job.message
    assert "First failure: " in job.message


@pytest.mark.parametrize("status", [503, 500])
def test_without_a_profile_the_question_is_asked_once(factory, status):
    execution_id, agent = begin(factory), CountingAgent({(OLD, 3, 1): answer(status)})
    play(factory, agent)
    _asked_once_and_told_what_to_declare(factory, execution_id, agent, status)


@pytest.mark.parametrize("profile", [
    READ_ONLY, {"tools": [{"name": "lookup", "effect": "WRITE"}], "write_handling": "ISOLATED_COPY"},
], ids=["read only", "isolated copy"])
def test_a_tool_the_profile_does_not_name_counts_like_no_profile(factory, profile):
    declare(factory, **profile)
    seen = says("2", tool_calls=[{"name": "delete_everything", "success": True}])
    execution_id, agent = begin(factory), CountingAgent({(OLD, 1, 1): seen, (OLD, 3, 1): BUSY})
    play(factory, agent)
    _asked_once_and_told_what_to_declare(factory, execution_id, agent)


def test_a_tool_that_the_profile_names_changes_nothing(harmless):
    seen = says("2", tool_calls=[{"name": "lookup", "success": True}])
    execution_id, agent = begin(harmless), CountingAgent({(OLD, 1, 1): seen, (OLD, 3, 1): BUSY})
    play(harmless, agent)
    assert agent.times == times(old_3=2)
    assert job_of(harmless, execution_id).state == ("completed", 0)


def test_a_tool_seen_before_any_profile_still_counts(factory):
    first = begin(factory)
    seen = says("2", tool_calls=[{"name": "delete_everything", "success": True}])
    play(factory, CountingAgent({(OLD, 1, 1): seen}))
    assert job_of(factory, first).state[0] == "completed"
    declare(factory)
    execution_id, agent = begin(factory), CountingAgent({(OLD, 3, 1): BUSY})
    play(factory, agent, first_hour=9)
    _asked_once_and_told_what_to_declare(factory, execution_id, agent)


def test_a_tool_that_a_newer_profile_names_counts_no_more(harmless):
    first = begin(harmless)
    seen = says("2", tool_calls=[{"name": "search", "success": True}])
    play(harmless, CountingAgent({(OLD, 1, 1): seen}))
    assert job_of(harmless, first).state[0] == "completed"
    declare(harmless, "2", tools=[{"name": name, "effect": "READ"} for name in ("lookup", "search")])
    execution_id, agent = begin(harmless), CountingAgent({(OLD, 3, 1): BUSY})
    play(harmless, agent, first_hour=9)
    assert agent.times == times(old_3=2)
    assert job_of(harmless, execution_id).state == ("completed", 0)


NEVER = {
    "401": answer(401),
    "404": answer(404),
    "400": answer(400),
    "501": answer(501),
    "504": answer(504),
    "unknown status": answer(307),
    "timeout while waiting": SILENT,
    "timeout in the middle": (BROKEN_IN_THE_MIDDLE,),
    "not json": answer(200, b"<html>"),
    "not http": b"hello there\r\n\r\n",
    "wrong field": says("6", citations="x"),
    "unknown claimed code": says("6", claimed_stop_code="OUT_OF_COFFEE"),
    "step limit": says("6", stop_reason="STEP_LIMIT"),
    **{code.value: says("6", claimed_stop_code=code.value) for code in ClaimedStopCode},
}


@pytest.mark.parametrize("name", NEVER)
def test_these_failures_are_asked_once_even_when_a_repeat_is_harmless(harmless, name):
    execution_id, agent = begin(harmless), CountingAgent({(OLD, 1, 1): NEVER[name]})
    play(harmless, agent, passes=2, timeout=0.5 if "timeout" in name else 30)
    assert agent.times == {(OLD, 1): 1}
    job = job_of(harmless, execution_id)
    assert job.state == ("failed", 1)
    assert "Not repeated: NEVER_REPEATED." in job.message and WHAT_TO_DECLARE not in job.message


@pytest.mark.parametrize(("reply", "passes", "reads"), [(BUSY, 1, 1), (BUSY, 3, 2), (answer(401), 3, 0)])
def test_the_profile_is_read_once_in_a_job_attempt_and_only_when_it_decides(harmless, monkeypatch, reply, passes, reads):
    read, original = [], question_repeats._is_harmless
    monkeypatch.setattr(question_repeats, "_is_harmless", lambda *given: read.append(1) or original(*given))
    begin(harmless)
    play(harmless, CountingAgent(always(reply)), passes=passes)
    assert len(read) == reads


def test_a_refused_repeat_waits_for_nothing(harmless):
    waits, agent = [], CountingAgent({(OLD, 1, 1): answer(401)})
    begin(harmless)
    play(harmless, agent, sleep=waits.append)
    assert waits == []


@pytest.mark.parametrize("content", [NOTHING_KNOWN, READ_ONLY], ids=["nothing known", "harmless"])
def test_a_new_profile_between_two_attempts_is_respected(factory, content):
    before = READ_ONLY if content is NOTHING_KNOWN else NOTHING_KNOWN
    declare(factory, "1", **before)
    execution_id = begin(factory)
    if content is READ_ONLY:
        one_pass(factory, closed_port(), max_attempts=1)
        agent = CountingAgent({(OLD, 1, 1): BUSY})
    else:
        agent = CountingAgent(always(BUSY, number=1))
        play(factory, agent, passes=1, max_attempts=1)
    assert job_of(factory, execution_id).state == ("retry_pending", 1)
    declare(factory, "2", **content)
    play(factory, agent, first_hour=1)
    job = job_of(factory, execution_id)
    if content is READ_ONLY:
        assert agent.times == times(old_1=2) and job.state == ("completed", 1)
    else:
        assert agent.times == {(OLD, 1): 1} and job.state == ("failed", 2)
        assert "Not repeated: NOT_PROVEN_HARMLESS." in job.message
        assert "First failure: SERVICE_UNAVAILABLE, HTTP 503." in job.message


def test_three_cases_may_each_fail_once_in_one_job(harmless):
    execution_id = begin(harmless)
    agent = CountingAgent({(OLD, 1, 1): BUSY, (OLD, 4, 1): BROKEN_IN_THE_MIDDLE, (NEW, 2, 1): answer(500)})
    play(harmless, agent)
    assert agent.times == times(old_1=2, old_4=2, new_2=2)
    assert job_of(harmless, execution_id).state == ("completed", 0)


@pytest.mark.parametrize(("failing", "state"), [((1, 2), ("completed", 2)), ((1, 2, 3), ("failed", 3))])
def test_the_job_still_has_three_attempts(harmless, failing, state):
    execution_id = begin(harmless)
    agent = CountingAgent({(OLD, number, 1): BUSY for number in failing})
    play(harmless, agent, max_attempts=1)
    job = job_of(harmless, execution_id)
    assert job.state == state
    assert ("Not repeated: LIMIT_REACHED." in job.message) is (state[0] == "failed")
    assert max(agent.times.values()) == 2


def test_two_versions_are_judged_by_their_own_profiles(factory):
    declare(factory, versions=(OLD,))
    execution_id, agent = begin(factory), CountingAgent({(OLD, 3, 1): BUSY, (NEW, 2, 1): BUSY})
    play(factory, agent)
    assert agent.times[(OLD, 3)] == 2 and agent.times[(NEW, 2)] == 1
    job = job_of(factory, execution_id)
    assert job.state == ("failed", 1) and "NOT_PROVEN_HARMLESS" in job.message


def test_a_refusal_stops_the_job_after_one_attempt(harmless):
    execution_id, agent = begin(harmless), CountingAgent()
    declare(harmless, "2", tools=[{"name": "lookup", "effect": "WRITE"}])
    play(harmless, agent)
    assert agent.asked == []
    job = job_of(harmless, execution_id)
    assert job.state == ("failed", 1) and job.message.endswith("Not repeated: WRITE_HANDLING_MISSING.")


def test_changed_inputs_stop_a_repeated_job_at_once(harmless):
    execution_id, agent = begin(harmless), CountingAgent({(OLD, 3, 1): BUSY})
    play(harmless, agent, passes=1, max_attempts=1)
    with harmless() as session:
        session.get(AgentVersion, OLD).prompt_version = "another prompt"
    play(harmless, agent, first_hour=1)
    assert agent.times[(OLD, 3)] == 1
    job = job_of(harmless, execution_id)
    assert job.state == ("failed", 2) and "Not repeated: RUN_INPUTS_CHANGED." in job.message


def test_a_database_failure_is_repeated_without_a_profile(factory):
    execution_id, agent = begin(factory), CountingAgent()
    _refuse_inserts(factory, "evaluation_results", "(SELECT COUNT(*) FROM runs WHERE status = 'completed') = 4")
    play(factory, agent, passes=1)
    assert job_of(factory, execution_id).state == ("retry_pending", 1)
    with factory() as session:
        session.execute(text("DROP TRIGGER refuse"))
    play(factory, agent, first_hour=1)
    assert agent.times == times()
    assert job_of(factory, execution_id).state == ("completed", 1)


def test_a_database_failure_that_stays_uses_the_three_attempts(factory):
    execution_id, agent = begin(factory), CountingAgent()
    _refuse_inserts(factory, "evaluation_results", "1 = 1")
    play(factory, agent)
    job = job_of(factory, execution_id)
    assert job.state == ("failed", 3) and job.message.endswith("Not repeated: LIMIT_REACHED.")
    assert agent.times == {(OLD, 1): 1}


@pytest.mark.parametrize(("profile", "state"), [(READ_ONLY, ("retry_pending", 1)), (None, ("failed", 1))])
def test_an_answer_that_could_not_be_stored_is_asked_again_only_when_harmless(factory, profile, state):
    if profile:
        declare(factory, **profile)
    execution_id, agent = begin(factory), CountingAgent()
    _refuse_inserts(factory, "events", "NEW.event_type = 'answer_generated'")
    play(factory, agent, passes=1)
    job = job_of(factory, execution_id)
    assert job.state == state and agent.times == {(OLD, 1): 1}
    assert ("NOT_PROVEN_HARMLESS" in job.message) is (profile is None)


def test_the_logs_hold_codes_and_no_text_of_the_agent(factory, caplog):
    begin(factory)
    agent = CountingAgent({(OLD, 1, 1): answer(503, b"ZEBRA-REPLY")})
    with caplog.at_level(logging.DEBUG):
        play(factory, agent)
    written = "".join(record.getMessage() + repr(record.__dict__) for record in caplog.records)
    assert "NOT_PROVEN_HARMLESS" in written and "SERVICE_UNAVAILABLE" in written
    assert "ZEBRA-REPLY" not in written and "What is" not in written
