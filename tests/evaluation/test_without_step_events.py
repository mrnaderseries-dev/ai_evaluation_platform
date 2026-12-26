"""
An agent that sends no events is recorded and measured exactly as before step events.

Since phase 5C, ``context_assembled`` no longer copies the question. The test puts
the question of the case back there, so the recorded hash proves that nothing else changed.
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import select

from ai_eval_platform.evaluation.plan_executor import AgentAnswer, AgentModelCall, AgentToolCall
from ai_eval_platform.storage.models import CoverageGapOccurrence, EvaluationCase, EvaluationResult, Event, Run

from tests.evaluation.test_run_lifecycle import (  # noqa: F401
    AnswerInvoker,
    engine,
    make_executor,
    plan,
    seeded,
    session_factory,
)

RECORDED = "08be13fd67a16dad6c102541b59a26426bdb5ce54b0a5e2c7d639f268849ae50"


def answer():
    return AgentAnswer(
        content="4", latency_ms=12,
        tool_calls=(
            AgentToolCall(name="search", arguments={"q": 1}, result="r", latency_ms=3, success=True),
            AgentToolCall(name="calc", error="bad", success=False, error_code="E1"),
        ),
        model_calls=(
            AgentModelCall(model="m", version="1", provider="p", input_tokens=5, output_tokens=2, latency_ms=4.5),
            AgentModelCall(model="n"),
        ),
        context_resources=("doc-1", "doc-2"), context_contents=("text",), citations=("doc-1",),
    )


def recorded(session_factory):
    with session_factory() as session:
        runs = list(session.scalars(select(Run).order_by(Run.started_at)))
        rows = {row.event_id: row for row in session.scalars(select(Event))}
        numbers = {run.run_id: str(index) for index, run in enumerate(runs)}
        labels = {key: f"{numbers[r.run_id]}/{r.producer_id}/{r.sequence_number}" for key, r in rows.items()}

        questions = {
            row.run_id: session.get(EvaluationCase, row.payload["evaluation_case_id"]).question
            for row in rows.values() if row.event_type == "run_started"
        }
        assert not any("query_text" in row.payload for row in rows.values())

        def payload(row):
            if row.event_type != "context_assembled":
                return row.payload
            return {**row.payload, "query_text": questions[row.run_id]}

        def clean(value):
            text = json.dumps(value, sort_keys=True, default=str)
            for run_id, number in numbers.items():
                text = text.replace(run_id, f"run-{number}")
            return text

        shown = sorted(
            [labels[key], labels.get(row.parent_event_id), row.event_type, row.evidence_basis, str(row.occurred_at),
             row.schema_version, row.system_id, row.system_version, row.trace_id, row.derived_from, clean(payload(row))]
            for key, row in rows.items()
        )
        results = sorted(
            [numbers[row.run_id], row.metric_name, row.score, row.passed, clean(row.metrics)]
            for row in session.scalars(select(EvaluationResult))
        )
        gaps = sorted(
            [row.kind, row.code, row.stage, numbers.get(row.run_id)] for row in session.scalars(select(CoverageGapOccurrence))
        )
        states = [[run.status, run.completeness, run.final_answer, run.duration_ms, run.event_count] for run in runs]
    assert (len(shown), len(states)) == (4 * 10, 4)
    return hashlib.sha256(json.dumps([shown, results, gaps, states], default=str).encode()).hexdigest()


def test_events_metrics_gaps_and_states_are_those_recorded(session_factory, plan):
    make_executor(plan, AnswerInvoker(answer())).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory)
    assert recorded(session_factory) == RECORDED
