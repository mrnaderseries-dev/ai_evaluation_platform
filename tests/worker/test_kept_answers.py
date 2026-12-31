"""When a job is repeated, a case that has an answer in this job is measured again and not asked again."""

from __future__ import annotations

import shutil
from collections import Counter
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event, select, text

from ai_eval_platform.datasets.lifecycle import compute_content_hash, finalize_dataset_version
from ai_eval_platform.release.domain import JobNotContinued
from ai_eval_platform.storage.models import (
    AgentCallAttempt,
    AgentVersion,
    Base,
    CoverageGapOccurrence,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationRun,
    Event,
    PersistedPlanExecution,
    Run,
    Tenant,
)

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_http_invoker import invoker
from tests.evaluation.test_agent_failure_codes import serving
from tests.evaluation.test_run_attempts import _refuse_inserts
from tests.integration.postgres_support import SessionFactory
from tests.release.conftest import DATASET_VERSION_ID, build_plan
from tests.release.semantics4_support import OTHER_TENANT, TENANT, seed
from tests.worker.dying_worker import trigger
from tests.worker.kept_answer_support import (
    CASES,
    EVERY_QUESTION,
    NEW,
    OLD,
    REFUSED,
    CountingAgent,
    a_repeated_job_decides_like_an_undisturbed_one,
    begin,
    everything,
    no_case_was_asked_after_its_answer,
    nothing_old_changed,
    result_of,
    says,
    stored,
    the_killed_worker_keeps_its_two_answers,
    times,
    work,
)

SECOND_DATASET = "ds-2"


def _do_not_wait_for_the_disk(connection, _record):
    connection.execute("PRAGMA synchronous = OFF")


@pytest.fixture(scope="session")
def empty_database(tmp_path_factory):
    path = tmp_path_factory.mktemp("empty") / "empty.db"
    engine = create_engine(f"sqlite+pysqlite:///{path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    engine.dispose()
    return path


@pytest.fixture()
def new_database(tmp_path, empty_database):
    factories = []

    def create(tenant_id=None, profile=True):
        path = shutil.copy(empty_database, tmp_path / f"{uuid4().hex}.db")
        url = f"sqlite+pysqlite:///{path.as_posix()}"
        factory = SessionFactory(url)
        factories.append(factory)
        event.listen(factory.engine, "connect", _do_not_wait_for_the_disk)
        seed(factory, n=CASES, tenant_id=tenant_id)
        if profile:
            declare(factory)
        return factory

    yield create
    for factory in factories:
        factory.dispose()


def undisturbed(new_database, special=None):
    factory = new_database()
    execution_id = begin(factory)
    agent = CountingAgent(special)
    work(factory, agent)
    assert agent.times == times()
    return result_of(factory, execution_id)


def same(found, wanted):
    assert found.__dict__ == wanted.__dict__


def stopped_at_the_third(factory, plan=None, side=OLD):
    execution_id = begin(factory, plan)
    work(factory, CountingAgent({(side, 3, 1): REFUSED}))
    return execution_id


def test_a_case_that_fails_once_leaves_the_first_two_answers_alone(new_database):
    factory = new_database()
    execution_id = begin(factory)
    agent = CountingAgent({(OLD, 3, 1): REFUSED})
    work(factory, agent)
    before = everything(factory)
    assert [row["status"] for row in before["evaluation_runs"].values()] == ["failed"]

    work(factory, agent, first_hour=1)

    assert agent.times == times(old_3=2)
    nothing_old_changed(before, everything(factory))
    assert Counter(row["status"] for row in stored(factory, EvaluationRun).values()) == {"failed": 1, "completed": 2}
    assert len(stored(factory, Run)) == len(stored(factory, AgentCallAttempt)) == 11
    no_case_was_asked_after_its_answer(factory, execution_id)
    same(result_of(factory, execution_id), undisturbed(new_database))


@pytest.mark.parametrize(("first", "second"), [("2", "wrong"), ("wrong", "2"), ("", "2")])
def test_the_first_answer_is_kept_in_the_scores_and_in_the_decision(new_database, first, second):
    factory = new_database()
    execution_id = begin(factory)
    agent = CountingAgent({(NEW, 1, 1): says(first), (NEW, 1, 2): says(second), (NEW, 3, 1): REFUSED})
    work(factory, agent, passes=2)
    assert agent.times == times(new_3=2)
    found = result_of(factory, execution_id)
    assert found.answers[(NEW, "case-001")] == first
    same(found, undisturbed(new_database, {(NEW, 1, 1): says(first)}))


@pytest.mark.parametrize("tenant_id", [None, TENANT])
def test_the_complete_decision_is_the_one_of_an_undisturbed_job(new_database, tenant_id):
    a_repeated_job_decides_like_an_undisturbed_one(new_database(tenant_id), new_database(tenant_id), tenant_id)


def test_the_next_worker_keeps_the_answers_of_a_killed_one(new_database):
    factory = new_database()
    execution_id = the_killed_worker_keeps_its_two_answers(factory.url, factory)
    same(result_of(factory, execution_id), undisturbed(new_database))


def test_an_answer_of_one_version_is_never_used_for_the_other(new_database):
    factory = new_database()
    execution_id = begin(factory)
    agent = CountingAgent({(NEW, 1, 1): says("new says one"), (NEW, 2, 1): REFUSED})
    work(factory, agent)
    assert agent.asked == EVERY_QUESTION[:7]
    work(factory, agent, first_hour=1)
    assert agent.times == times(new_2=2)
    answers = result_of(factory, execution_id).answers
    assert (answers[(OLD, "case-001")], answers[(NEW, "case-001")]) == ("2", "new says one")


def _add_a_second_dataset(factory):
    with factory() as session:
        session.add(Dataset(dataset_id="second", name="Second Set"))
        session.add(DatasetVersion(dataset_version_id=SECOND_DATASET, dataset_id="second", version="1", case_count=CASES))
        for case in list(session.scalars(select(EvaluationCase))):
            session.add(EvaluationCase(
                case_id=f"second-{case.case_id}", dataset_version_id=SECOND_DATASET,
                external_case_id=case.external_case_id, question=case.question,
                expected_answer=case.expected_answer, metadata_json=dict(case.metadata_json),
            ))
        session.flush()
        finalize_dataset_version(session, SECOND_DATASET)


def test_an_answer_of_one_dataset_is_never_used_for_the_other(new_database):
    factory = new_database()
    _add_a_second_dataset(factory)
    execution_id = begin(
        factory, build_plan().model_copy(update={"selected_dataset_version_ids": (DATASET_VERSION_ID, SECOND_DATASET)})
    )
    agent = CountingAgent({(OLD, 2, 2): REFUSED, (OLD, 1, 2): says("second")})
    work(factory, agent)
    assert agent.asked == [*EVERY_QUESTION[:5], (OLD, 1), (OLD, 2)]
    work(factory, agent, first_hour=1)

    assert agent.times == Counter({**{key: 2 for key in EVERY_QUESTION}, (OLD, 2): 3})
    found = result_of(factory, execution_id)
    assert found.pairs == [(side, dataset) for side in (OLD, NEW) for dataset in (DATASET_VERSION_ID, SECOND_DATASET)]
    assert (found.answers[(OLD, "case-001")], found.answers[(OLD, "second-case-001")]) == ("2", "second")


def test_an_answer_of_one_tenant_is_never_used_for_the_other(new_database):
    factory = new_database()
    with factory() as session:
        session.add_all(Tenant(tenant_id=name, name=name, slug=name) for name in (TENANT, OTHER_TENANT))
    plan = build_plan()
    first = begin(factory, plan, TENANT)
    work(factory, CountingAgent({(OLD, 1, 1): says("of the first tenant"), (OLD, 3, 1): REFUSED}))
    with factory() as session:
        session.get(PersistedPlanExecution, first).status = "failed"
    second = begin(factory, plan.model_copy(update={"plan_id": f"{plan.plan_id}-other"}), OTHER_TENANT)
    agent = CountingAgent()
    work(factory, agent, first_hour=1)
    assert agent.times == times()
    assert result_of(factory, second).answers[(OLD, "case-001")] == "2"
    with factory() as session:
        owners = {row.tenant_id for row in session.scalars(select(AgentCallAttempt).where(AgentCallAttempt.execution_id == second))}
    assert owners == {OTHER_TENANT}


def test_a_result_that_cannot_be_stored_costs_no_new_request(new_database):
    factory = new_database()
    execution_id = begin(factory)
    everyone_answered = f"(SELECT COUNT(*) FROM runs WHERE status = 'completed') = {len(EVERY_QUESTION)}"
    _refuse_inserts(factory, "evaluation_results", everyone_answered)
    agent = CountingAgent()
    work(factory, agent)
    assert agent.times == times()
    assert stored(factory, PersistedPlanExecution)[execution_id]["status"] == "retry_pending"
    before = everything(factory)
    with factory() as session:
        session.execute(text("DROP TRIGGER refuse"))

    work(factory, agent, first_hour=1)

    assert agent.times == times()
    nothing_old_changed(before, everything(factory))
    assert len(stored(factory, Run)) == len(EVERY_QUESTION)
    same(result_of(factory, execution_id), undisturbed(new_database))


def test_a_second_job_of_the_same_plan_asks_every_case_again(new_database):
    factory = new_database()
    first = begin(factory)
    agent = CountingAgent()
    work(factory, agent)
    second = begin(factory)
    assert second != first
    work(factory, agent, first_hour=1)
    assert agent.times == times() + times()
    assert result_of(factory, second).pairs == result_of(factory, first).pairs


def test_a_job_without_attempt_rows_is_asked_again_as_before(new_database):
    factory = new_database()
    execution_id = stopped_at_the_third(factory)
    with factory() as session:
        session.execute(delete(AgentCallAttempt))
    agent = CountingAgent()
    work(factory, agent, first_hour=1)
    assert agent.times == times()
    same(result_of(factory, execution_id), undisturbed(new_database))


@pytest.mark.parametrize(("no_answer", "asked"), [
    (REFUSED, 2),
    (says("6", stop_reason="STEP_LIMIT"), 1),
    (says("6", claimed_stop_code="MODEL_UNAVAILABLE"), 1),
], ids=["refused request", "step limit", "claimed stop code"])
def test_a_run_that_failed_is_not_an_answer(new_database, no_answer, asked):
    factory = new_database()
    execution_id = begin(factory)
    agent = CountingAgent({(OLD, 3, 1): no_answer})
    with serving(agent) as (url, _seen):
        service = trigger(factory, invoker(url, max_attempts=1), "operator")
        with pytest.raises(Exception, match="failed again"):
            service.execute(execution_id)
        if asked == 2:
            service.execute(execution_id)
        else:
            with pytest.raises(JobNotContinued, match="NEVER_REPEATED"):
                service.execute(execution_id)
    assert agent.times == (times(old_3=2) if asked == 2 else {(OLD, 1): 1, (OLD, 2): 1, (OLD, 3): 1})


def _open_again(row, _run):
    for name in ("ended_at", "http_status", "reached_agent"):
        setattr(row, name, None)


@pytest.mark.parametrize(("change", "asked_again"), [
    (_open_again, True),
    (lambda row, run: setattr(row, "failure_code", "WORKER_LOST"), True),
    (lambda row, run: setattr(run, "status", "failed"), False),
    (lambda row, run: setattr(run, "status", "running"), False),
], ids=["open row", "row with a failure", "failed run", "running run"])
def test_only_a_completed_run_with_a_closed_good_row_is_an_answer(new_database, change, asked_again):
    factory = new_database()
    stopped_at_the_third(factory)
    with factory() as session:
        row = session.scalar(select(AgentCallAttempt).where(AgentCallAttempt.case_id == "case-001"))
        change(row, session.get(Run, row.run_id))
    agent = CountingAgent()
    work(factory, agent, first_hour=1)
    assert agent.times == (times(old_2=0) - Counter() if asked_again else Counter())


def test_the_first_of_several_answers_is_taken(new_database):
    factory = new_database()
    execution_id = stopped_at_the_third(factory)
    with factory() as session:
        row = session.scalar(select(AgentCallAttempt).where(AgentCallAttempt.case_id == "case-001"))
        run, started = session.get(Run, row.run_id), session.get(Event, f"{row.run_id}:started")
        for old, changed in (
            (run, {"run_id": "0-later", "final_answer": "a later answer"}),
            (started, {"event_id": "0-later:started", "run_id": "0-later"}),
            (row, {"attempt_id": "0-later", "run_id": "0-later", "attempt_number": 2, "cause": "JOB"}),
        ):
            names = [item.key for item in type(old).__mapper__.column_attrs]
            session.add(type(old)(**{**{name: getattr(old, name) for name in names}, **changed}))
            session.flush()
    agent = CountingAgent()
    work(factory, agent, first_hour=1)
    assert agent.times == times(old_1=0, old_2=0) - Counter()
    assert result_of(factory, execution_id).answers[(OLD, "case-001")] == "2"


def _change_question(session):
    session.get(EvaluationCase, "case-001").question = "What is 9 + 9 changed?"
    session.flush()
    session.get(DatasetVersion, DATASET_VERSION_ID).content_hash = compute_content_hash(
        list(session.scalars(select(EvaluationCase)))
    )


def _change_prompt(session):
    session.get(AgentVersion, OLD).prompt_version = "another prompt"


def _change_settings(session):
    session.get(AgentVersion, OLD).config = {"temperature": 0.7}


def _remove_the_stored_inputs(session):
    run_id = session.scalar(select(AgentCallAttempt.run_id).where(AgentCallAttempt.case_id == "case-001"))
    session.delete(session.get(Event, f"{run_id}:started"))


@pytest.mark.parametrize(("change", "code", "named"), [
    (_change_question, "CASE_TEXT_CHANGED", "case-001"),
    (_change_prompt, "RUN_INPUTS_CHANGED", "prompt_version"),
    (_change_settings, "RUN_INPUTS_CHANGED", "run_settings"),
    (_remove_the_stored_inputs, "RUN_INPUTS_CHANGED", "case-001"),
])
def test_an_answer_to_another_question_or_with_other_inputs_stops_the_job(new_database, change, code, named):
    factory = new_database()
    execution_id = stopped_at_the_third(factory)
    with factory() as session:
        change(session)
    before = everything(factory)
    agent = CountingAgent()
    work(factory, agent, first_hour=1)
    assert agent.asked == []
    assert everything(factory) == before
    job = stored(factory, PersistedPlanExecution)[execution_id]
    assert named in job["error_message"]
    assert "What is" not in job["error_message"] and "another prompt" not in job["error_message"]
    assert [row["code"] for row in stored(factory, CoverageGapOccurrence).values() if row["kind"] == "EVALUATION_REFUSED"] == [code]


def test_removed_input_text_does_not_stop_the_job(new_database):
    factory = new_database()
    with factory() as session:
        version = session.get(DatasetVersion, DATASET_VERSION_ID)
        version.metadata_json = {**version.metadata_json, "data_class": "SYNTHETIC"}
    execution_id = stopped_at_the_third(factory)
    with factory() as session:
        for started in session.scalars(select(Event).where(Event.event_type == "run_started")):
            assert started.payload["input_text"]
            started.payload = {**started.payload, "input_text": None}
        for run in session.scalars(select(Run)):
            run.input_text = None
    agent = CountingAgent()
    work(factory, agent, first_hour=1)
    assert agent.times == times(old_1=0, old_2=0) - Counter()
    same(result_of(factory, execution_id), undisturbed(new_database))


def test_the_stored_answers_are_read_once_for_each_version_and_dataset(new_database):
    factory = new_database()
    stopped_at_the_third(factory, side=NEW)
    reads = []

    def count(_connection, _cursor, statement, *_rest):
        if statement.startswith("SELECT") and "FROM agent_call_attempts JOIN runs" in " ".join(statement.split()):
            reads.append(statement)

    event.listen(factory.engine, "before_cursor_execute", count)
    work(factory, CountingAgent(), first_hour=1)
    assert len(reads) == 2
