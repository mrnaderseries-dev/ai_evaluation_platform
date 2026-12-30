"""An agent behind a real HTTP server that counts what it is asked, and what a job left in the database."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from ai_eval_platform.storage.agent_call_numbers import call_numbers
from ai_eval_platform.storage.models import (
    AgentCallAttempt,
    EvaluationResult,
    EvaluationRun,
    Event,
    PersistedPlanExecution,
    PolicyDecision,
    Run,
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.test_agent_failure_codes import SILENT, answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION, build_plan
from tests.worker.dying_worker import URL_VARIABLE, trigger

REPO = Path(__file__).resolve().parents[2]
CASES = 5
OLD, NEW = BASELINE_VERSION, CANDIDATE_VERSION
EVERY_QUESTION = [(version, number) for version in (OLD, NEW) for number in range(1, CASES + 1)]
REFUSED = answer(503)


class CountingAgent:
    def __init__(self, special=None):
        self.asked = []
        self.special = special or {}

    def __call__(self, raw):
        request = json.loads(raw)
        key = (request["context"]["agent_version_id"], int(request["question"].split()[2]))
        self.asked.append(key)
        special = self.special.get((*key, self.asked.count(key)))
        return special if special is not None else says(str(2 * key[1]))

    @property
    def times(self):
        return Counter(self.asked)


def says(content, **more):
    document = {
        "content": content, "citations": ["doc-1"], "context_resources": ["doc-1", "doc-2"],
        "context_contents": [f"The answer is {content}.", "Unrelated text."], **more,
    }
    return answer(200, json.dumps(document).encode())


def begin(factory, plan=None, tenant_id=None):
    return trigger(factory, SimpleNamespace(), "api").begin(plan or build_plan(), tenant_id=tenant_id).execution_id


def work(factory, agent, passes=1, first_hour=0):
    asked_before = len(agent.asked)
    with serving(agent) as (url, seen):
        for number in range(first_hour, first_hour + passes):
            at = datetime.now(timezone.utc) + timedelta(hours=number)
            worker = EvaluationWorker(
                session_factory=factory, service=trigger(factory, invoker(url, max_attempts=1), f"worker-{number}"), clock=lambda: at
            )
            worker.run_once()
        assert len(seen) == len(agent.asked) - asked_before


def times(**changed):
    expected = Counter(EVERY_QUESTION)
    for name, count in changed.items():
        side, number = name.split("_")
        expected[(OLD if side == "old" else NEW, int(number))] = count
    return expected


def columns(row):
    return {column.key: getattr(row, column.key) for column in row.__table__.columns}


def stored(factory, model):
    key = next(iter(model.__table__.primary_key.columns)).key
    with factory() as session:
        return {getattr(row, key): columns(row) for row in session.scalars(select(model))}


def everything(factory):
    return {
        model.__tablename__: stored(factory, model)
        for model in (Run, Event, AgentCallAttempt, EvaluationRun, EvaluationResult)
    }


def nothing_old_changed(before, after):
    ended = [run_id for run_id, run in before["runs"].items() if run["status"] != "running"]
    assert ended
    assert all(after["runs"][run_id] == before["runs"][run_id] for run_id in ended)
    for table in ("events", "agent_call_attempts"):
        old = {key: row for key, row in before[table].items() if row["run_id"] in ended}
        now = {key: row for key, row in after[table].items() if row["run_id"] in ended}
        assert now == old
    for table in ("evaluation_runs", "evaluation_results"):
        assert {key: after[table][key] for key in before[table]} == before[table]


def result_of(factory, execution_id):
    """What a reader of the job sees; ids, times and latency differ between two jobs and are left out."""
    with factory() as session:
        job = session.get(PersistedPlanExecution, execution_id)
        assert job.status == "completed", job.error_message
        evaluation_runs = [session.get(EvaluationRun, key) for key in job.evaluation_run_ids]
        pairs = [(row.agent_version_id, row.dataset_version_id) for row in evaluation_runs]
        assert len(set(pairs)) == len(pairs)
        measured, answers = [], {}
        for evaluation_run in evaluation_runs:
            of_case = {}
            for row in session.scalars(
                select(EvaluationResult).where(EvaluationResult.evaluation_run_id == evaluation_run.evaluation_run_id)
            ):
                run = session.get(Run, row.run_id)
                assert run.agent_version_id == evaluation_run.agent_version_id
                assert run.metadata_json["evaluation_execution_id"] == execution_id
                of_case.setdefault(row.case_id, set()).add(row.run_id)
                answers[(evaluation_run.agent_version_id, row.case_id)] = run.final_answer
                if row.metric_name != "latency":
                    measured.append((
                        evaluation_run.agent_version_id, evaluation_run.dataset_version_id, row.case_id,
                        row.metric_name, row.score, row.passed, row.predicted_answer, run.completeness,
                    ))
            assert all(len(run_ids) == 1 for run_ids in of_case.values())
            assert len(of_case) == evaluation_run.total_cases
        decisions = [
            (row.outcome, row.rule_id, (row.details or {}).get("reasons"))
            for row in session.scalars(select(PolicyDecision).where(PolicyDecision.plan_id == job.plan_id))
        ]
        return SimpleNamespace(
            pairs=sorted(pairs), measured=sorted(measured, key=repr), decisions=decisions, answers=answers,
            counts=sorted((row.agent_version_id, row.passed_cases, row.failed_cases) for row in evaluation_runs),
        )


def no_case_was_asked_after_its_answer(factory, execution_id):
    with factory() as session:
        numbers = call_numbers(session, execution_id)
    assert {version: item.asked_again_after_an_answer for version, item in numbers.items()} == {OLD: (), NEW: ()}
    assert {(item.asked, item.final_success) for item in numbers.values()} == {(CASES, CASES)}


def a_repeated_job_decides_like_an_undisturbed_one(repeated, calm, tenant_id=None):
    agent = CountingAgent({(NEW, 2, 1): says("wrong"), (NEW, 2, 2): says("4"), (NEW, 4, 1): REFUSED})
    execution_id = begin(repeated, tenant_id=tenant_id)
    work(repeated, agent)
    before = everything(repeated)
    work(repeated, agent, first_hour=1)
    assert agent.times == times(new_4=2)
    nothing_old_changed(before, everything(repeated))
    no_case_was_asked_after_its_answer(repeated, execution_id)

    calm_id = begin(calm, tenant_id=tenant_id)
    work(calm, CountingAgent({(NEW, 2, 1): says("wrong")}))
    found, wanted = result_of(repeated, execution_id), result_of(calm, calm_id)
    assert found.answers[(NEW, "case-002")] == "wrong"
    assert len(found.decisions) == 1
    assert found.__dict__ == wanted.__dict__


def the_killed_worker_keeps_its_two_answers(url, factory):
    execution_id = begin(factory)
    agent = CountingAgent({(OLD, 3, 1): SILENT})
    with serving(agent) as (agent_url, _seen):
        child = subprocess.Popen(
            [sys.executable, "-m", "tests.worker.killed_http_worker", agent_url],
            cwd=REPO, env={**os.environ, URL_VARIABLE: url}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 60
            while len(agent.asked) < 3:
                assert child.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
        finally:
            child.kill()
            child.wait(timeout=60)
    assert agent.asked == [(OLD, 1), (OLD, 2), (OLD, 3)]
    before = everything(factory)
    assert sorted(run["status"] for run in before["runs"].values()) == ["completed", "completed", "running"]

    second = CountingAgent()
    work(factory, second, first_hour=1)
    assert second.times == times(old_1=0, old_2=0) - Counter()
    nothing_old_changed({**before, "evaluation_runs": {}}, everything(factory))
    no_case_was_asked_after_its_answer(factory, execution_id)
    lost = [row for row in stored(factory, AgentCallAttempt).values() if row["failure_code"] == "WORKER_LOST"]
    assert len(lost) == 1
    return execution_id
