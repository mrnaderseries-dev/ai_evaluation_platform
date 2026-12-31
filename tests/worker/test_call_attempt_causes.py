"""Each repeated question says why it was asked again: the job, a lost worker, or a person."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, func, select

from ai_eval_platform.evaluation.run_lifecycle import close_lost_runs
from ai_eval_platform.release import ReleaseExecutionError
from ai_eval_platform.storage.models import Base, PersistedPlanExecution
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import declare
from tests.evaluation.test_run_attempts import no_ended_run_has_an_open_row, rows
from tests.release.semantics4_support import Invoker
from tests.worker.dying_worker import healthy_worker, never_reached, trigger
from tests.worker.test_stuck_failed_jobs import _begin, _killed_after_failed, _later, _seeded

ALL_QUESTIONS = 20


@pytest.fixture()
def sqlite_database(tmp_path):
    url = f"sqlite+pysqlite:///{(tmp_path / 'jobs.db').as_posix()}"
    created = create_engine(url, future=True)
    Base.metadata.create_all(created)
    created.dispose()
    yield from _seeded(url)


class FailsOnTheThird(Invoker):
    asked = 0

    def invoke(self, **options):
        self.asked += 1
        if self.asked == 3:
            raise never_reached("the agent is broken")
        return super().invoke(**options)


def causes(factory):
    by_case = {}
    for row in sorted(no_ended_run_has_an_open_row(factory), key=lambda item: item.attempt_number):
        by_case.setdefault((row.agent_version_id, row.case_id), []).append(row.cause)
    assert len(by_case) == ALL_QUESTIONS
    return sorted(by_case.values())


def expected(repeated, cause):
    return [["FIRST"]] * (ALL_QUESTIONS - repeated) + [["FIRST", cause]] * repeated


def _fail_once(factory):
    execution_id = _begin(factory)
    EvaluationWorker(session_factory=factory, service=trigger(factory, FailsOnTheThird(), "first-worker")).run_once()
    assert len(no_ended_run_has_an_open_row(factory)) == 3
    return execution_id


def test_a_repeated_job_says_job(sqlite_database):
    _url, factory = sqlite_database
    _fail_once(factory)
    assert healthy_worker(factory, "next-worker", _later).run_once().completed == 1
    assert causes(factory) == expected(1, "JOB")


def test_a_job_continued_by_a_person_says_person(sqlite_database):
    _url, factory = sqlite_database
    execution_id = _begin(factory)
    with pytest.raises(ReleaseExecutionError):
        trigger(factory, FailsOnTheThird(), "first-person").execute(execution_id)
    (result,) = trigger(factory, Invoker(), "operator")._release.reconcile().results
    assert result.action == "resumed"
    assert causes(factory) == expected(1, "PERSON")


def a_dead_worker_leaves_one_lost_row(url, factory):
    execution_id = _begin(factory)
    declare(factory)
    _killed_after_failed(url, "HANG")

    before = rows(factory)
    assert [(row.cause, row.ended_at is None) for row in before] == [("FIRST", False), ("FIRST", True)]
    lost_id = before[1].attempt_id

    assert healthy_worker(factory, "next-worker", _later).run_once().completed == 1

    assert causes(factory) == expected(1, "RECLAIM")
    (lost,) = [row for row in rows(factory) if row.failure_code is not None]
    assert (lost.attempt_id, lost.failure_code, lost.reached_agent) == (lost_id, "WORKER_LOST", None)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(PersistedPlanExecution)) == 1
        assert close_lost_runs(session, [execution_id], now=_later()) == ()


def test_a_worker_that_really_dies_says_reclaim(sqlite_database):
    a_dead_worker_leaves_one_lost_row(*sqlite_database)
