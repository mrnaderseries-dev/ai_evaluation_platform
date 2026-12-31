"""A lost worker costs one attempt and one request, and every way to continue a job obeys the same limits."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, text

from ai_eval_platform.orchestration.change_trigger import build_change_trigger
from ai_eval_platform.release import ReleaseExecutionError
from ai_eval_platform.release.job_recovery import recover_lost_job
from ai_eval_platform.storage.models import (
    Agent,
    AgentCallAttempt,
    AgentVersion,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    Run,
)
from ai_eval_platform.storage.repositories import PersistedPlanExecutionRepository
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.evaluation.test_plan_executor import _dataset_descriptor
from tests.evaluation.test_run_attempts import SECRET, _refuse_inserts
from tests.release.conftest import AGENT_ID
from tests.release.semantics4_support import OTHER_TENANT, TENANT, evaluators
from tests.worker.dying_worker import trigger
from tests.worker.kept_answer_support import (
    NEW,
    OLD,
    CountingAgent,
    begin,
    everything,
    no_case_was_asked_after_its_answer,
    result_of,
    stored,
    times,
)
from tests.worker.lost_worker_support import (
    a_later_job,
    a_lost_job,
    a_sweep_passes_a_bad_job,
    a_worker_passes_a_bad_job,
    dies_before_asking,
    dies_while_asking,
    job_values,
    lapse,
    lost_runs,
    operator,
    rows_of_job,
    silent_at,
    state_of,
    statuses_of_runs,
    sweep,
    two_lost_jobs,
)
from tests.worker.repeat_support import BUSY, always, play, requests_of
from tests.worker.test_kept_answers import empty_database, new_database, undisturbed  # noqa: F401

LOST = ("WORKER_LOST", None, None)
WHAT_TO_DECLARE = "Declare a profile for this version"


@pytest.fixture()
def bare(new_database):  # noqa: F811
    return new_database(profile=False)


@pytest.fixture()
def harmless(new_database):  # noqa: F811
    return new_database()


def set_job(factory, execution_id, **values):
    with factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        for name, value in values.items():
            setattr(row, name, value)


def whole(factory):
    return {**everything(factory), "jobs": stored(factory, PersistedPlanExecution)}


def message_of(factory, execution_id):
    return job_values(factory, execution_id)["error_message"] or ""


def test_a_worker_that_always_dies_during_a_request_asks_three_times(harmless):
    execution_id, agent = begin(harmless), CountingAgent(silent_at(3))
    for lost in range(3):
        assert dies_while_asking(harmless, agent, execution_id)
        assert state_of(harmless, execution_id) == ("running", lost)
    play(harmless, agent, passes=3)
    assert agent.times == {(OLD, 1): 1, (OLD, 2): 1, (OLD, 3): 3}
    assert [row[1:] for row in requests_of(harmless)] == [LOST] * 3
    assert [row[0] for row in requests_of(harmless)] == ["FIRST", "RECLAIM", "RECLAIM"]
    assert state_of(harmless, execution_id) == ("failed", 3)
    row = job_values(harmless, execution_id)
    assert row["error_message"].endswith("Not repeated: LIMIT_REACHED. First failure: WORKER_LOST.")
    assert (row["lease_owner"], row["lease_expires_at"]) == (None, None) and row["completed_at"] is not None
    assert [plan["status"] for plan in stored(harmless, PersistedEvaluationPlan).values()] == ["failed"]


def test_without_a_profile_the_interrupted_question_is_not_asked_again(bare):
    execution_id, _agent = a_lost_job(bare)
    second = CountingAgent()
    play(bare, second, passes=2)
    assert second.asked == []
    assert state_of(bare, execution_id) == ("failed", 1)
    message = message_of(bare, execution_id)
    assert "Not repeated: NOT_PROVEN_HARMLESS." in message and WHAT_TO_DECLARE in message
    assert message.endswith("First failure: WORKER_LOST.")
    assert "running" not in statuses_of_runs(bare)


@pytest.mark.parametrize("profile", [True, False], ids=["harmless", "no profile"])
def test_a_worker_that_always_dies_before_a_request_gets_three_attempts(new_database, profile):  # noqa: F811
    factory = new_database(profile=profile)
    execution_id = begin(factory)
    for lost in range(3):
        dies_before_asking(factory, execution_id)
        assert state_of(factory, execution_id) == ("running", lost)
    agent = CountingAgent()
    play(factory, agent, passes=2)
    assert agent.asked == [] and stored(factory, Run) == {}
    assert state_of(factory, execution_id) == ("failed", 3)
    assert message_of(factory, execution_id).endswith("Not repeated: LIMIT_REACHED. First failure: WORKER_LOST.")


def test_a_loss_without_an_open_request_needs_no_profile(bare):
    execution_id = begin(bare)
    dies_before_asking(bare, execution_id)
    agent = CountingAgent()
    play(bare, agent, passes=1)
    assert agent.times == times()
    assert state_of(bare, execution_id) == ("completed", 1)


@pytest.mark.parametrize("tenant_id", [None, TENANT])
def test_a_worker_that_dies_once_changes_nothing_in_the_decision(new_database, tenant_id):  # noqa: F811
    factory = new_database(tenant_id)
    execution_id, agent = a_lost_job(factory)
    play(factory, agent, passes=1)
    assert agent.times == times(old_3=2)
    assert state_of(factory, execution_id) == ("completed", 1)
    no_case_was_asked_after_its_answer(factory, execution_id)
    assert result_of(factory, execution_id).__dict__ == undisturbed(new_database).__dict__


def test_a_loss_and_two_failed_requests_share_the_limit_of_the_question(harmless):
    execution_id, agent = a_lost_job(harmless)
    agent.special = always(BUSY)
    play(harmless, agent, passes=4)
    assert agent.times[(OLD, 3)] == 3
    assert [row[:2] for row in requests_of(harmless)] == [
        ("FIRST", "WORKER_LOST"), ("RECLAIM", "SERVICE_UNAVAILABLE"), ("HTTP", "SERVICE_UNAVAILABLE"),
    ]
    assert state_of(harmless, execution_id) == ("failed", 2)
    assert message_of(harmless, execution_id).endswith("Not repeated: LIMIT_REACHED. First failure: WORKER_LOST.")


def test_failures_and_losses_share_the_limit_of_the_job(harmless):
    execution_id = begin(harmless)
    agent = CountingAgent({(OLD, 1, 1): BUSY, (OLD, 4, 1): BUSY, **silent_at(2, times=(1,))})
    play(harmless, agent, passes=1, max_attempts=1)
    assert state_of(harmless, execution_id) == ("retry_pending", 1)
    set_job(harmless, execution_id, available_at=None)
    assert dies_while_asking(harmless, agent, execution_id)
    play(harmless, agent, passes=3, max_attempts=1)
    assert agent.times == {(OLD, 1): 2, (OLD, 2): 2, (OLD, 3): 1, (OLD, 4): 1}
    assert state_of(harmless, execution_id) == ("failed", 3)
    assert "Not repeated: LIMIT_REACHED." in message_of(harmless, execution_id)


def test_a_question_that_must_not_be_repeated_is_not_asked_after_a_loss_either(harmless):
    execution_id = begin(harmless)
    play(harmless, CountingAgent({(OLD, 3, 1): answer(401)}), passes=1)
    set_job(harmless, execution_id, status="running", attempt_count=0, lease_owner="dead", completed_at=None)
    lapse(harmless, execution_id)
    agent = CountingAgent()
    play(harmless, agent, passes=2)
    assert agent.asked == []
    assert state_of(harmless, execution_id) == ("failed", 2)
    assert "Not repeated: NEVER_REPEATED. First failure: AUTH_REJECTED, HTTP 401." in message_of(harmless, execution_id)


def test_a_crash_during_the_recovery_counts_nothing(harmless):
    execution_id, _agent = a_lost_job(harmless)
    before = whole(harmless)
    _refuse_inserts(harmless, "events", "NEW.event_type = 'run_failed'")
    agent = CountingAgent()
    play(harmless, agent, passes=1)
    sweep(harmless, agent)
    assert agent.asked == [] and whole(harmless) == before
    with harmless() as session:
        session.execute(text("DROP TRIGGER refuse"))
    play(harmless, agent, passes=1)
    assert state_of(harmless, execution_id) == ("completed", 1)
    assert len(lost_runs(harmless)) == 1


def _refuse_the_recovery_of(factory, execution_id):
    (run_id,) = [key for key, row in rows_of_job(factory, execution_id)[2].items() if row["status"] == "running"]
    _refuse_inserts(factory, "events", f"NEW.event_type = 'run_failed' AND NEW.run_id = '{run_id}'")


def test_a_worker_passes_a_bad_job_and_takes_a_waiting_one(harmless, caplog):
    bad, _agent = a_lost_job(harmless)
    good = a_later_job(harmless)
    _refuse_the_recovery_of(harmless, bad)
    a_worker_passes_a_bad_job(harmless, bad, good, caplog, SECRET)


@pytest.mark.parametrize("passes", [a_worker_passes_a_bad_job, a_sweep_passes_a_bad_job], ids=["worker", "sweep"])
def test_a_bad_job_does_not_stop_the_recovery_of_the_next(harmless, caplog, passes):
    bad, good = two_lost_jobs(harmless)
    _refuse_the_recovery_of(harmless, bad)
    passes(harmless, bad, good, caplog, SECRET)


def test_a_claim_hands_out_the_jobs_on_both_sides_of_a_bad_one(harmless):
    first = a_later_job(harmless, "first")
    set_job(harmless, first, available_at=datetime.now(timezone.utc) + timedelta(days=1))
    bad, _agent = a_lost_job(harmless)
    last = a_later_job(harmless, "last")
    set_job(harmless, first, available_at=None)
    _refuse_the_recovery_of(harmless, bad)
    before = rows_of_job(harmless, bad)
    worker = EvaluationWorker(
        session_factory=harmless, service=trigger(harmless, invoker("http://127.0.0.1:9/"), "next"), batch_size=2
    )
    assert worker.claim() == (first, last)
    assert [job_values(harmless, item)["lease_owner"] for item in (first, last)] == ["next", "next"]
    assert rows_of_job(harmless, bad) == before


def _add_jobs(factory, jobs):
    now = datetime.now(timezone.utc)
    with factory() as session:
        plan = {
            column.key: getattr(session.query(PersistedEvaluationPlan).first(), column.key)
            for column in PersistedEvaluationPlan.__table__.columns
        }
        for name, status, attempts, age, lease in jobs:
            session.add(PersistedEvaluationPlan(**{**plan, "plan_id": f"plan-{name}"}))
            session.flush()
            session.add(PersistedPlanExecution(
                execution_id=name, plan_id=f"plan-{name}", status=status, attempt_count=attempts, evaluation_run_ids=[],
                created_at=now - timedelta(hours=age), lease_expires_at=lease and now + timedelta(hours=lease),
            ))


def test_a_sweep_reads_lost_jobs_first_and_then_the_newest_failed_ones(harmless):
    begin(harmless)
    _add_jobs(harmless, [
        ("failed-old", "failed", 1, 9, None), ("failed-new", "failed", 2, 2, None), ("at-limit", "failed", 3, 1, None),
        ("lost-old", "running", 3, 8, -1), ("lost-new", "running", 0, 1, None), ("alive", "running", 0, 9, 1),
    ])
    with harmless() as session:
        read = PersistedPlanExecutionRepository(session).list_reconcilable
        now = datetime.now(timezone.utc)
        found = [row.execution_id for row in read(now=now)]
        assert found == ["lost-old", "lost-new", "failed-new", "failed-old"]
        assert [row.execution_id for row in read(now=now, limit=3)] == found[:3]


def test_failed_jobs_that_never_continue_do_not_hide_a_lost_one(harmless):
    execution_id, agent = a_lost_job(harmless)
    _add_jobs(harmless, [(f"at-limit-{number}", "failed", 3, 50 + number, None) for number in range(26)])
    (result,) = sweep(harmless, agent).results
    assert (result.execution_id, result.action) == (execution_id, "resumed")


def test_two_that_saw_the_same_loss_count_it_once(harmless):
    execution_id, _agent = a_lost_job(harmless)
    token = job_values(harmless, execution_id)["lease_token"]
    now = datetime.now(timezone.utc)

    def recover(owner):
        with harmless() as session:
            return recover_lost_job(
                session, execution_id=execution_id, observed_token=token, owner=owner, now=now,
                lease_expires_at=now + timedelta(minutes=5),
            )

    first = recover("first")
    after = whole(harmless)
    second = recover("second")
    assert (first.lease_token, first.ended, len(first.closed_runs)) == (token + 1, False, 1)
    assert (second.handed_over, second.ended, second.closed_runs) == (False, False, ())
    assert whole(harmless) == after and state_of(harmless, execution_id) == ("running", 1)


@pytest.mark.parametrize("profile", [True, False], ids=["harmless", "no profile"])
def test_a_job_without_stored_attempts_follows_the_same_rule(new_database, profile):  # noqa: F811
    factory = new_database(profile=profile)
    execution_id, _agent = a_lost_job(factory)
    with factory() as session:
        session.execute(delete(AgentCallAttempt))
    agent = CountingAgent()
    play(factory, agent, passes=2)
    assert state_of(factory, execution_id) == (("completed", 1) if profile else ("failed", 1))
    assert bool(agent.asked) is profile
    assert profile or "Not repeated: NOT_PROVEN_HARMLESS." in message_of(factory, execution_id)


def test_the_worker_reports_the_job_it_ended(bare):
    execution_id, _agent = a_lost_job(bare)
    with serving(CountingAgent()) as (url, seen):
        report = EvaluationWorker(session_factory=bare, service=trigger(bare, invoker(url), "next")).run_once()
        assert seen == []
    assert (report.claimed, report.failed) == ((), 1)
    assert state_of(bare, execution_id) == ("failed", 1)


def test_a_sweep_recovers_a_lost_job_and_counts_it(harmless):
    execution_id, agent = a_lost_job(harmless)
    (result,) = sweep(harmless, agent).results
    assert (result.action, bool(result.decision_id)) == ("resumed", True)
    assert agent.times == times(old_3=2)
    assert state_of(harmless, execution_id) == ("completed", 1)
    assert [row[:2] for row in requests_of(harmless)] == [("FIRST", "WORKER_LOST"), ("PERSON", None)]
    assert set(statuses_of_runs(harmless)) == {"completed", "failed"}
    assert sweep(harmless, agent).scanned == 0


def test_a_sweep_ends_a_lost_job_that_may_not_be_repeated(bare):
    execution_id, _agent = a_lost_job(bare)
    agent = CountingAgent()
    (result,) = sweep(bare, agent).results
    assert result.action == "ended" and "NOT_PROVEN_HARMLESS" in result.reason
    assert state_of(bare, execution_id) == ("failed", 1)
    after = whole(bare)
    report = sweep(bare, agent)
    assert [item.action for item in report.results] == ["skipped"] and not report.complete
    assert agent.asked == [] and whole(bare) == after


def test_a_sweep_leaves_a_live_lease_alone(harmless):
    execution_id, agent = a_lost_job(harmless)
    set_job(harmless, execution_id, lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=5))
    before = whole(harmless)
    assert sweep(harmless, agent).scanned == 0
    with serving(agent) as (url, _seen), pytest.raises(ReleaseExecutionError, match="live lease"):
        operator(harmless, url).resume_execution(execution_id)
    assert whole(harmless) == before


def test_a_lease_that_lapses_during_the_check_is_not_taken_without_counting(harmless, monkeypatch):
    execution_id, agent = a_lost_job(harmless)
    before = whole(harmless)
    with serving(agent) as (url, seen):
        service = operator(harmless, url)
        monkeypatch.setattr(service, "_recover_if_lost", lambda *_observed: False)
        with pytest.raises(ReleaseExecutionError, match="changed by another worker"):
            service.resume_execution(execution_id)
        assert seen == []
    assert whole(harmless) == before


def failed_by_a_person(factory, reply=BUSY):
    execution_id, agent = begin(factory), CountingAgent({(OLD, 3, 1): reply})
    with serving(agent) as (url, _seen), pytest.raises(ReleaseExecutionError):
        operator(factory, url, max_attempts=1).resume_execution(execution_id)
    return execution_id, agent


def test_a_sweep_continues_a_failed_job_that_may_be_repeated(harmless):
    execution_id, agent = failed_by_a_person(harmless)
    assert state_of(harmless, execution_id) == ("failed", 1)
    (result,) = sweep(harmless, agent).results
    assert result.action == "resumed"
    assert agent.times == times(old_3=2)
    assert state_of(harmless, execution_id) == ("completed", 1)
    assert [row[0] for row in requests_of(harmless)] == ["FIRST", "PERSON"]


def test_sweeps_stop_at_three_attempts(harmless):
    execution_id = begin(harmless)
    agent = CountingAgent({(OLD, number, 1): BUSY for number in range(1, 5)})
    with serving(agent) as (url, _seen), pytest.raises(ReleaseExecutionError):
        operator(harmless, url, max_attempts=1).resume_execution(execution_id)
    for attempts in (2, 3):
        sweep(harmless, agent, max_attempts=1)
        assert state_of(harmless, execution_id) == ("failed", attempts)
    before = whole(harmless)
    asked = list(agent.asked)
    assert "LIMIT_REACHED" in message_of(harmless, execution_id)
    for _sweep in range(2):
        assert sweep(harmless, agent, max_attempts=1).scanned == 0
    with serving(agent) as (url, _seen), pytest.raises(ReleaseExecutionError, match="LIMIT_REACHED"):
        operator(harmless, url).resume_execution(execution_id)
    assert agent.asked == asked and whole(harmless) == before


@pytest.mark.parametrize(("reply", "profile", "code"), [
    (answer(401), True, "NEVER_REPEATED"),
    (answer(504), True, "NEVER_REPEATED"),
    (answer(200, b'{"content": "", "stop_reason": "STEP_LIMIT"}'), True, "NEVER_REPEATED"),
    (BUSY, False, "NOT_PROVEN_HARMLESS"),
], ids=["401", "504", "step limit", "no profile"])
def test_a_sweep_leaves_a_failed_job_that_must_not_be_repeated(new_database, reply, profile, code):  # noqa: F811
    factory = new_database(profile=profile)
    execution_id = begin(factory)
    play(factory, CountingAgent({(OLD, 3, 1): reply}), passes=1)
    assert state_of(factory, execution_id) == ("failed", 1)
    before, agent = whole(factory), CountingAgent()
    for _sweep in range(2):
        (result,) = sweep(factory, agent).results
        assert result.action == "skipped" and f"Not repeated: {code}." in result.reason
    assert agent.asked == [] and whole(factory) == before


def test_a_profile_declared_later_lets_a_sweep_continue(bare):
    execution_id = begin(bare)
    play(bare, CountingAgent({(OLD, 3, 1): BUSY}), passes=1)
    declare(bare)
    agent = CountingAgent()
    (result,) = sweep(bare, agent).results
    assert result.action == "resumed"
    assert agent.times == times(old_1=0, old_2=0) - Counter()
    assert state_of(bare, execution_id) == ("completed", 1)


def test_a_sweep_at_the_request_limit_asks_nothing(harmless):
    execution_id, agent = begin(harmless), CountingAgent(always(BUSY))
    play(harmless, agent, passes=2)
    assert agent.times[(OLD, 3)] == 3 and state_of(harmless, execution_id) == ("failed", 2)
    before = whole(harmless)
    (result,) = sweep(harmless, agent).results
    assert result.action == "skipped" and "LIMIT_REACHED" in result.reason
    assert agent.times[(OLD, 3)] == 3 and whole(harmless) == before


def _a_changed_version(factory):
    with factory() as session:
        session.get(Agent, AGENT_ID).metadata_json = {
            "agent_type": "agentic_rag", "capabilities": ["retrieval", "grounding"],
        }
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for number, version in enumerate((OLD, NEW)):
            row = session.get(AgentVersion, version)
            row.prompt_version, row.code_hash = f"p{number}", "code-1"
            row.config = {"retriever": {"type": "faiss"}}
            row.created_at = start + timedelta(seconds=number)


def _poll(factory, agent, **settings):
    with serving(agent) as (url, _seen):
        changes = build_change_trigger(
            factory, invoker(url, **settings), datasets=(_dataset_descriptor(),), evaluators=evaluators()
        )
        (outcome,) = changes.poll_once().outcomes
    return outcome


def _failed_by_the_trigger(factory, reply):
    _a_changed_version(factory)
    agent = CountingAgent({(OLD, 3, 1): reply})
    assert _poll(factory, agent, max_attempts=1).action == "failed"
    (execution_id,) = stored(factory, PersistedPlanExecution)
    assert state_of(factory, execution_id) == ("failed", 1)
    return execution_id, agent


def test_the_change_trigger_continues_a_failed_job_that_may_be_repeated(harmless):
    execution_id, agent = _failed_by_the_trigger(harmless, BUSY)
    outcome = _poll(harmless, agent)
    assert outcome.action == "resumed", outcome.reason
    assert agent.times == times(old_3=2)
    assert state_of(harmless, execution_id) == ("completed", 1)


@pytest.mark.parametrize(("reply", "profile", "attempts", "code"), [
    (answer(401), True, 1, "NEVER_REPEATED"),
    (BUSY, False, 1, "NOT_PROVEN_HARMLESS"),
    (BUSY, True, 3, "LIMIT_REACHED"),
], ids=["401", "no profile", "limit"])
def test_the_change_trigger_reports_why_it_does_not_continue(new_database, reply, profile, attempts, code):  # noqa: F811
    factory = new_database(profile=profile)
    execution_id, agent = _failed_by_the_trigger(factory, reply)
    set_job(factory, execution_id, attempt_count=attempts)
    before, asked = whole(factory), list(agent.asked)
    for _time in range(2):
        outcome = _poll(factory, agent)
        assert outcome.action == "refused" and f"Not repeated: {code}." in outcome.reason
        assert outcome.execution_id == execution_id
    assert agent.asked == asked and whole(factory) == before


@pytest.mark.parametrize("taken", [("other-worker", 1), ("stale-worker", 1), ("other-worker", 0)])
def test_a_worker_without_its_lease_opens_no_further_case(harmless, taken):
    execution_id, now = begin(harmless), {}
    owner, step = taken

    def lose_the_lease(_raw):
        with harmless() as session:
            row = session.get(PersistedPlanExecution, execution_id)
            row.lease_owner, row.lease_token = owner, row.lease_token + step
        now.update(job_values(harmless, execution_id))
        return CountingAgent()(_raw)

    agent = CountingAgent()
    special = {3: lose_the_lease}

    def answers(raw):
        reply = agent(raw)
        return special.pop(len(agent.asked), lambda _raw: reply)(raw)

    with serving(answers) as (url, _seen):
        report = EvaluationWorker(
            session_factory=harmless, service=trigger(harmless, invoker(url), "stale-worker")
        ).run_once()
    assert agent.asked == [(OLD, 1), (OLD, 2), (OLD, 3)]
    assert report.skipped == 1
    assert len(stored(harmless, Run)) == len(stored(harmless, AgentCallAttempt)) == 3
    assert job_values(harmless, execution_id) == now


def test_a_recovery_touches_no_other_tenant(new_database):  # noqa: F811
    factory = new_database(TENANT)
    execution_id, agent = a_lost_job(factory, tenant_id=TENANT)
    with factory() as session:
        plan = {
            column.key: getattr(session.query(PersistedEvaluationPlan).one(), column.key)
            for column in PersistedEvaluationPlan.__table__.columns
        }
        session.add(PersistedEvaluationPlan(**{**plan, "plan_id": "plan-other", "tenant_id": OTHER_TENANT}))
        session.flush()
        session.add(PersistedPlanExecution(
            execution_id="exec-other", plan_id="plan-other", status="running", evaluation_run_ids=[],
            tenant_id=OTHER_TENANT, lease_owner="other", lease_token=4,
            lease_expires_at=datetime.now(timezone.utc) + timedelta(days=9),
        ))
        session.add(Run(
            run_id="run-other", agent_id=AGENT_ID, status="running", tenant_id=OTHER_TENANT,
            started_at=datetime.now(timezone.utc), metadata_json={"evaluation_execution_id": "exec-other"},
        ))
    before = whole(factory)
    play(factory, agent, passes=2)
    after = whole(factory)
    assert state_of(factory, execution_id) == ("completed", 1)
    assert after["jobs"]["exec-other"] == before["jobs"]["exec-other"]
    assert after["runs"]["run-other"] == before["runs"]["run-other"]
