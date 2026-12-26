"""Readers of several ``model_output`` events in one run (phase 3B item 5)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from ai_eval_platform.evaluation.domain import ModelInfo, TokenUsage
from ai_eval_platform.evaluation.evaluators.latency import LatencyEvaluator
from ai_eval_platform.evaluation.result_mapper import measurement_to_result
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.statistics.event_telemetry import _NUMERIC_EVENT_FIELDS
from ai_eval_platform.storage.models import Event, Run

START = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)


def _run() -> Run:
    return Run(
        run_id="run-1",
        agent_id="agent-1",
        agent_version_id="v1",
        status="completed",
        input_text="q",
        final_answer="a",
        duration_ms=100,
        metadata_json={},
    )


def _output(number: int, **payload: Any) -> Event:
    return Event(
        event_id=f"out-{number}",
        run_id="run-1",
        producer_id="agent:agent-1",
        evidence_basis="CLAIMED",
        sequence_number=number,
        event_type="model_output",
        occurred_at=START,
        payload={"model_id": "m-a", "output_id": f"o{number}", **payload},
    )


def _build(*events: Event):
    return EvaluationTargetBuilder().build(_run(), list(events))


def test_token_totals_are_sums_over_every_call():
    target = _build(
        _output(1, input_tokens=10, output_tokens=2, total_tokens=12),
        _output(2, input_tokens=7, output_tokens=5, total_tokens=12),
        _output(3, input_tokens=1, output_tokens=1, total_tokens=2),
    )

    assert target.context.token_usage == TokenUsage(
        input_tokens=18, output_tokens=8, total_tokens=26
    )


def test_a_total_is_unknown_when_any_call_does_not_report_it():
    target = _build(
        _output(1, input_tokens=10, output_tokens=2),
        _output(2, input_tokens=7),
    )

    assert target.context.token_usage == TokenUsage(
        input_tokens=17, output_tokens=None, total_tokens=None
    )


def test_tokens_are_unknown_when_no_call_reports_any():
    target = _build(_output(1), _output(2))

    assert target.context.token_usage is None


def test_one_call_keeps_exactly_its_reported_tokens():
    target = _build(_output(1, input_tokens=40, output_tokens=12))

    assert target.context.token_usage == TokenUsage(input_tokens=40, output_tokens=12)


def test_the_persisted_token_usage_of_one_call_is_unchanged():
    target = _build(_output(1, input_tokens=40, output_tokens=12))
    measurement = LatencyEvaluator().evaluate(target)

    assert measurement_to_result(measurement, target).token_usage == {
        "input_tokens": 40,
        "output_tokens": 12,
    }


def test_one_answering_model_is_the_target_model():
    target = _build(
        _output(1, model_version="1", provider="p"),
        _output(2, model_version="1", provider="p"),
    )

    assert target.context.model == ModelInfo(name="m-a", version="1", provider="p")


def test_several_answering_models_keep_the_last_reported_as_the_target_model():
    target = _build(_output(1), _output(2, model_id="m-b"))

    assert target.context.model == ModelInfo(name="m-b")


def test_every_call_adds_its_own_latency_phase():
    target = _build(_output(1, latency_ms=5), _output(2, latency_ms=7))

    assert [(p.name, p.duration_ms) for p in target.context.latency_phases] == [
        ("llm", 5),
        ("llm", 7),
    ]


def test_the_model_called_fallback_still_applies_without_a_model_output():
    called = Event(
        event_id="called",
        run_id="run-1",
        sequence_number=1,
        event_type="model_called",
        occurred_at=START,
        payload={"model_id": "m-c", "input_tokens": 9},
    )

    target = _build(called)

    assert target.context.model == ModelInfo(name="m-c")
    assert target.context.token_usage == TokenUsage(input_tokens=9)


@pytest.mark.parametrize("field", ["latency_ms", "input_tokens", "output_tokens"])
def test_event_telemetry_already_reads_each_call_on_its_own(field):
    assert field in _NUMERIC_EVENT_FIELDS["model_output"]
