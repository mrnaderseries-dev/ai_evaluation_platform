"""The real worker never asks again after a claimed stop code or a step limit; every other failure is repeated as before."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.storage.models import (
    CoverageGapOccurrence,
    EvaluationResult,
    Event,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    Run,
)
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.step_support import healthy
from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.release.conftest import build_plan, engine, seeded, session_factory  # noqa: F401
from tests.release.semantics4_support import evaluators


def work(session_factory, *bodies):
    def reply(body):
        def respond(raw):
            run = SimpleNamespace(**json.loads(raw)["run"])
            return answer(200, json.dumps({**body, "events": healthy(run)}).encode())

        return respond

    now = [datetime.now(timezone.utc)]
    with serving(*map(reply, bodies)) as (url, seen):
        service = ApiTriggerService(
            session_factory=session_factory,
            invoker=HttpAgentInvoker(url=url, sleep=lambda _seconds: None),
            evaluators=evaluators(),
        )
        execution_id = service.begin(build_plan()).execution_id
        worker = EvaluationWorker(session_factory=session_factory, service=service, clock=lambda: now[0])
        for _ in range(5):
            if not worker.run_once().worked:
                break
            now[0] += timedelta(hours=1)
        asked = len(seen)

    with session_factory() as session:
        job = session.get(PersistedPlanExecution, execution_id)
        return SimpleNamespace(
            asked=asked,
            job=(job.status, job.attempt_count, job.max_attempts),
            runs=[run.status for run in session.scalars(select(Run))],
            finals=[
                (row.payload["stop_reason"], row.payload.get("claimed_stop_code"))
                for row in session.scalars(select(Event).where(Event.event_type == "run_failed"))
            ],
            steps=session.scalar(select(func.count()).select_from(Event).where(Event.producer_id.like("agent:%"))),
            results=session.scalar(select(func.count()).select_from(EvaluationResult)),
            bundles=session.scalar(select(func.count()).select_from(PersistedEvidenceBundle)),
            refused=[
                row.code
                for row in session.scalars(
                    select(CoverageGapOccurrence).where(CoverageGapOccurrence.kind == "EVENT_REFUSED")
                )
            ],
        )


@pytest.mark.parametrize("code", ["CONTEXT_LIMIT", "INVALID_STEPS", "MODEL_UNAVAILABLE", "TOOL_UNAVAILABLE"])
def test_a_claimed_code_is_asked_once_even_when_the_next_answer_would_be_right(session_factory, seeded, code):
    done = work(session_factory, {"claimed_stop_code": code}, {"content": "4"})

    assert (done.asked, done.job, done.runs) == (1, ("failed", 1, 3), ["failed"])
    assert done.finals == [("AGENT_ERROR", code)]
    assert (done.steps, done.results, done.bundles) == (6, 0, 0)


def test_a_step_limit_is_asked_once_even_when_the_next_answer_would_be_right(session_factory, seeded):
    done = work(session_factory, {"stop_reason": "STEP_LIMIT"}, {"content": "4"})

    assert (done.asked, done.job, done.runs) == (1, ("failed", 1, 3), ["failed"])
    assert done.finals == [("STEP_LIMIT", None)]
    assert (done.steps, done.results, done.bundles) == (6, 0, 0)


def test_an_unknown_code_is_repeated_as_invalid_output_with_one_gap_for_each_run(session_factory, seeded):
    done = work(session_factory, {"claimed_stop_code": "OUT_OF_COFFEE"})

    assert (done.asked, done.job) == (3, ("failed", 3, 3))
    assert done.finals == [("INVALID_OUTPUT", None)] * 3
    assert done.refused == ["OUT_OF_COFFEE"] * 3


def test_an_empty_answer_is_never_asked_again(session_factory, seeded):
    done = work(session_factory, {"content": ""})

    assert done.job[0] == "completed"
    assert done.asked == len(done.runs) and set(done.runs) == {"completed"}
