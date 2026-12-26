"""Contract 4.1: a confidential question is stored in its dataset case and nowhere else."""

from __future__ import annotations

import hashlib
import json
import logging

import pytest
from sqlalchemy import select

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.evaluation.plan_executor import AgentToolCall
from ai_eval_platform.observability.logging import JsonFormatter
from ai_eval_platform.storage.models import (
    EvaluationResult,
    Event,
    OutboxEvent,
    PersistedPlanExecution,
    PolicyDecision,
    Run,
)

from tests.observability.conftest import otel_spans
from tests.release import test_gaps_never_change_a_release as recorded_release
from tests.release.privacy_support import (
    CASE_PLACE,
    MARKER,
    RecordingJudge,
    ToolInvoker,
    declare,
    places,
    question,
    run_release,
    seed_marked,
    span_text,
)
from tests.release.semantics4_support import Invoker, plan4, rules4
from tests.release.test_3c2_never_changes_a_release import RECORDED
from tests.release.test_gaps_never_change_a_release import SEMANTICS, _measured, _release

CONFIDENTIAL = [None, "CONFIDENTIAL", "public"]
OPEN = ["SYNTHETIC", "PUBLIC"]


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("data_class", CONFIDENTIAL)
def test_a_full_release_keeps_the_question_only_in_its_case(session_factory, engine, otel_spans, caplog, data_class):
    otel_spans.clear()
    caplog.set_level(logging.DEBUG)
    seed_marked(session_factory, data_class)
    invoker, judge = ToolInvoker(tool_calls=(AgentToolCall(name="calc", result="ok", latency_ms=1),)), RecordingJudge()
    execution_id, report = run_release(session_factory, plan4(judge=True), rules4(), invoker, judge=judge)

    assert report.completed == 1
    assert set(places(engine)) == {CASE_PLACE}
    assert MARKER not in caplog.text
    assert MARKER not in "".join(JsonFormatter("t").format(record) for record in caplog.records)
    assert MARKER not in span_text(otel_spans) and otel_spans.get_finished_spans()

    expected = {_digest(question(index)) for index in range(1, 9)}
    with session_factory() as session:
        assert session.get(PersistedPlanExecution, execution_id).status == "completed"
        assert session.scalar(select(PolicyDecision)) is not None
        assert list(session.scalars(select(OutboxEvent)))
        assert set(session.scalars(select(Run.input_text))) == {None}
        started = [e.payload for e in session.scalars(select(Event).where(Event.event_type == "run_started"))]
    assert len(started) == 16 and {item["input_sha256"] for item in started} == expected
    assert set(invoker.questions) == {question(index) for index in range(1, 9)}
    claims = [prompt for prompt in judge.prompts if prompt.startswith("You check each CLAIM")]
    assert len(claims) == 16 and all(MARKER in prompt for prompt in claims)


@pytest.mark.parametrize("data_class", OPEN)
def test_synthetic_and_public_text_is_still_stored_in_full(session_factory, engine, data_class):
    seed_marked(session_factory, data_class)
    run_release(session_factory, plan4(), rules4(), ToolInvoker())
    assert set(places(engine)) == {CASE_PLACE, ("runs", "input_text"), ("events", "payload", "run_started")}


def test_copies_the_agent_makes_itself_are_known(session_factory, engine):
    seed_marked(session_factory, None)

    class Echo(ToolInvoker):
        def invoke(self, **kwargs):
            self.extra = {
                "content": kwargs["question"],
                "tool_calls": (AgentToolCall(name="t", arguments={"q": kwargs["question"]}, result=kwargs["question"]),),
                "context_contents": (kwargs["question"], "x"),
            }
            return super().invoke(**kwargs)

    run_release(session_factory, plan4(judge=True), rules4(), Echo())
    assert set(places(engine)) == {
        CASE_PLACE,
        ("runs", "final_answer"),
        ("evaluation_results", "predicted_answer"),
        ("evaluation_results", "metrics"),
        ("events", "payload", "answer_generated"),
        ("events", "payload", "context_assembled"),
        ("events", "payload", "tool_called"),
        ("events", "payload", "tool_completed"),
        ("event_observations", "attributes"),
        ("evidence_records", "attributes"),
    }


@pytest.mark.parametrize("wrap", [
    lambda text: f"422 for {text}",
    lambda text: "422 " + json.dumps({"input": {"question": text}}),
    lambda text: "422 " + json.dumps({"input": {"question": text}})[:52] + "…",
], ids=["plain", "json", "cut"])
@pytest.mark.parametrize("data_class", [None, "PUBLIC"])
def test_an_agent_error_that_repeats_the_question_is_stored_without_it(
    session_factory, engine, otel_spans, caplog, wrap, data_class
):
    otel_spans.clear()
    caplog.set_level(logging.DEBUG)
    seed_marked(session_factory, data_class)

    class Failing(Invoker):
        def invoke(self, **kwargs):
            raise RuntimeError(wrap(kwargs["question"]))

    execution_id, report = run_release(session_factory, plan4(), rules4(), Failing())
    assert report.retried == 1
    with session_factory() as session:
        stored = session.get(PersistedPlanExecution, execution_id)
        assert "422" in stored.error_message
        assert session.scalar(select(Run.error_type)) == "RuntimeError"
    if data_class is None:
        assert set(places(engine)) == {CASE_PLACE}
        assert "What is" not in stored.error_message and "for case" not in stored.error_message
        assert MARKER not in caplog.text and MARKER not in span_text(otel_spans)
    else:
        assert "What is" in stored.error_message


@pytest.mark.parametrize("data_class", [None, "CONFIDENTIAL", *OPEN])
@pytest.mark.parametrize(
    ("semantics", "rules", "plan"), [pytest.param(item.id, *item.values[:2], id=item.id) for item in SEMANTICS]
)
def test_the_data_class_changes_no_decision_and_no_metric(session_factory, monkeypatch, semantics, rules, plan, data_class):
    original = recorded_release.seed

    def seed(factory, **options):
        original(factory, **options)
        declare(factory, data_class)

    monkeypatch.setattr(recorded_release, "seed", seed)
    outcome = _release(session_factory, rules(), plan(), Invoker(), profile=False)
    measured = _measured(session_factory)
    assert content_hash([list(map(str, outcome)), [list(map(str, row)) for row in measured]]) == RECORDED[semantics]
    with session_factory() as session:
        texts = set(session.scalars(select(Run.input_text)))
    assert (texts == {None}) == (data_class not in OPEN)


def test_the_judge_evidence_is_the_same_for_every_class(session_factory, engine):
    def judged():
        with session_factory() as session:
            return sorted(
                (row.case_id, json.dumps(row.metrics, sort_keys=True))
                for row in session.scalars(select(EvaluationResult).where(EvaluationResult.metric_name == "claim_support"))
            )

    seed_marked(session_factory, None, n=5)
    run_release(session_factory, plan4(judge=True), rules4(), Invoker(), judge=RecordingJudge())
    hidden = judged()
    with session_factory() as session:
        session.execute(EvaluationResult.__table__.delete())
    declare(session_factory, "PUBLIC")
    second = plan4(judge=True).model_copy(update={"plan_id": "second"})
    run_release(session_factory, second, rules4(), Invoker(), judge=RecordingJudge())
    assert hidden and judged() == hidden
    assert all('"status": "success"' in metrics for _case, metrics in hidden)
