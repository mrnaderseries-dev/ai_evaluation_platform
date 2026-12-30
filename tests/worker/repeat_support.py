"""A job whose agent fails on purpose, and what the user sees of that job afterwards."""

from __future__ import annotations

import socket
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import select

from ai_eval_platform.storage.models import AgentCallAttempt, PersistedPlanExecution
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import NOTHING_KNOWN, READ_ONLY, declare
from tests.evaluation.test_agent_failure_codes import answer, serving
from tests.evaluation.test_http_invoker import invoker
from tests.worker.dying_worker import trigger
from tests.worker.kept_answer_support import OLD

BUSY = answer(503)
BROKEN_IN_THE_MIDDLE = answer(200, b'{"con', missing=95)

__all__ = [
    "BROKEN_IN_THE_MIDDLE", "BUSY", "NOTHING_KNOWN", "READ_ONLY", "always", "closed_port", "declare", "job_of",
    "one_pass", "play", "requests_of",
]


def always(reply, version=OLD, number=3):
    return {(version, number, time): reply for time in range(1, 20)}


def one_pass(factory, url, hour=0, name=None, **settings):
    at = datetime.now(timezone.utc) + timedelta(hours=hour)
    service = trigger(factory, invoker(url, **settings), name or f"worker-{hour}")
    return EvaluationWorker(session_factory=factory, service=service, clock=lambda: at).run_once()


def play(factory, agent, passes=5, first_hour=0, **settings):
    before = len(agent.asked)
    with serving(agent) as (url, seen):
        for hour in range(first_hour, first_hour + passes):
            one_pass(factory, url, hour, **settings)
        assert len(seen) == len(agent.asked) - before


def closed_port():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return f"http://127.0.0.1:{listener.getsockname()[1]}/"


def job_of(factory, execution_id):
    with factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        return SimpleNamespace(state=(row.status, row.attempt_count), message=row.error_message or "")


def requests_of(factory, version=OLD, case_id="case-003"):
    with factory() as session:
        return [
            (row.cause, row.failure_code, row.http_status, row.reached_agent)
            for row in session.scalars(
                select(AgentCallAttempt)
                .where(AgentCallAttempt.agent_version_id == version, AgentCallAttempt.case_id == case_id)
                .order_by(AgentCallAttempt.attempt_number)
            )
        ]
