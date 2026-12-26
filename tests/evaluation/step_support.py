from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from ai_eval_platform.evaluation.plan_executor import AgentAnswer
from ai_eval_platform.storage.event_order import order_events
from ai_eval_platform.storage.models import CoverageGapOccurrence, Event, Run

from tests.evaluation.test_run_lifecycle import START, make_executor

AGENT = "agent:agent-1"


def at(seconds=1):
    return (START + timedelta(seconds=seconds)).isoformat()


def step(event_id, event_type, number, payload, **extra):
    return {
        "event_id": event_id,
        "event_type": event_type,
        "timestamp": at(),
        "sequence_number": number,
        "payload": payload,
        **extra,
    }


def called(event_id, number, call, arguments=None, tool="search", **extra):
    return step(
        event_id, "tool_called", number,
        {"call_id": call, "tool_id": tool, "tool_name": tool, "arguments": arguments or {}}, **extra,
    )


def completed(event_id, number, call, result="ok", tool="search", **extra):
    return step(
        event_id, "tool_completed", number,
        {"call_id": call, "tool_id": tool, "tool_name": tool, "result": result,
         "success": True, "error_code": None, "latency_ms": 5}, **extra,
    )


def model(event_id, number, name="m-1", **extra):
    return step(
        event_id, "model_output", number,
        {"model_id": name, "model_version": "1", "provider": "p", "output_id": event_id,
         "input_tokens": 10, "output_tokens": 2, "latency_ms": 7}, **extra,
    )


def healthy(run):
    r = run.run_id[:20]
    return [
        model(f"{r}-m1", 1, parent_event_id=run.started_event_id),
        called(f"{r}-c1", 2, "1", {"q": "a"}, parent_event_id=f"{r}-m1", derived_from=[f"{r}-m1"]),
        completed(f"{r}-d1", 3, "1", "one", parent_event_id=f"{r}-m1"),
        model(f"{r}-m2", 4, parent_event_id=f"{r}-d1", derived_from=[f"{r}-d1"]),
        called(f"{r}-c2", 5, "2", {"q": "b"}, parent_event_id=f"{r}-m2", derived_from=[]),
        completed(f"{r}-d2", 6, "2", "two", parent_event_id=f"{r}-m2"),
    ]


class StepAgent:
    accepts_run_context = True

    def __init__(self, build=healthy, **answer):
        self.build = build
        self.answer = {"content": "4", "latency_ms": 9, **answer}
        self.runs = []

    def invoke(self, *, agent_id, agent_version_id, agent_version, question, run):
        self.runs.append(run)
        return AgentAnswer(events=tuple(self.build(run)), **self.answer)


def execute(plan, session_factory, agent, name="exec-1"):
    return make_executor(plan, agent, lambda: START).execute(plan=plan, execution_id=name, session_factory=session_factory)


def runs(session_factory):
    with session_factory() as session:
        return list(session.scalars(select(Run).order_by(Run.started_at, Run.run_id)))


def events(session_factory, run_id, producer=None):
    with session_factory() as session:
        rows = order_events(session.scalars(select(Event).where(Event.run_id == run_id))).events
    return [row for row in rows if producer is None or row.producer_id == producer]


def gap_rows(session_factory):
    with session_factory() as session:
        return sorted(
            (row.kind, row.code, row.stage) for row in session.scalars(select(CoverageGapOccurrence))
        )
