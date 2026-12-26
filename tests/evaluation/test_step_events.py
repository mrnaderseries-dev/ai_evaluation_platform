"""Step events reported by an agent: what is accepted, what is refused and what is stored."""

from __future__ import annotations

from datetime import timedelta

import pytest

from ai_eval_platform.evaluation.errors import EvaluationExecutionError
from ai_eval_platform.evaluation.plan_executor import AgentAnswer, AgentModelCall, AgentToolCall
from ai_eval_platform.evaluation.step_events import ALLOWED_STEP_TYPES, TIME_TOLERANCE
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.schemas.events.lifecycle_events import StopReason
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.event_dependencies import event_dependencies
from ai_eval_platform.storage.models import Event

from tests.evaluation.step_support import (
    AGENT,
    StepAgent,
    called,
    completed,
    events,
    execute,
    gap_rows,
    healthy,
    model,
    runs,
    step,
)
from tests.evaluation.test_run_lifecycle import engine, plan, seeded, session_factory  # noqa: F401

REFUSED_TYPES = {
    "run_started", "run_completed", "run_failed", "answer_generated", "evaluation_completed",
    "policy_checked", "policy_allowed", "policy_blocked", "behavior_rule_triggered",
    "human_review_requested", "human_review_completed",
}


def refused(plan, session_factory, build, code, **answer):
    with pytest.raises(EvaluationExecutionError) as caught:
        execute(plan, session_factory, StepAgent(build, **answer))
    assert caught.value.stop_reason is StopReason.INVALID_OUTPUT
    (run,) = [row for row in runs(session_factory) if row.status == "failed"]
    stored = events(session_factory, run.run_id)
    assert [row.event_type for row in stored] == ["run_started", "run_failed"]
    assert stored[-1].payload["stop_reason"] == "INVALID_OUTPUT"
    assert ("EVENT_REFUSED", code, "agent_output") in gap_rows(session_factory)
    return str(caught.value)


def with_first(**changes):
    def build(run):
        first, *rest = healthy(run)
        first.update(changes)
        return [{k: v for k, v in first.items() if v != "DROP"}, *rest]
    return build


def test_the_steps_are_stored_as_sent_under_the_platform_envelope(session_factory, plan):
    agent = StepAgent()
    execute(plan, session_factory, agent)
    assert len(agent.runs) == 4
    for sent in agent.runs:
        assert (sent.producer_id, sent.schema_version) == (AGENT, "1.1")
        stored = events(session_factory, sent.run_id)
        assert stored[0].event_id == sent.started_event_id
        steps = [row for row in stored if row.producer_id == AGENT]
        for row, item in zip(steps, healthy(sent), strict=True):
            assert (row.event_id, row.event_type, row.sequence_number, row.parent_event_id, row.payload) == (
                item["event_id"], item["event_type"], item["sequence_number"], item["parent_event_id"], item["payload"]
            )
            assert row.derived_from == item.get("derived_from")
            assert (row.evidence_basis, row.schema_version, row.system_id) == ("CLAIMED", "1.1", "ai-eval-platform")
        answer, final = stored[-2:]
        assert (answer.event_type, answer.producer_id, answer.evidence_basis) == ("answer_generated", "worker", "OBSERVED")
        assert answer.parent_event_id == steps[-1].event_id
        assert final.payload["last_sequence"] == {"worker": 3, AGENT: 6}
        assert "answering_models" not in final.payload
    assert {row.completeness for row in runs(session_factory)} == {"COMPLETE"}
    assert not [row for row in gap_rows(session_factory) if row[2] == "agent_output"]


def test_the_list_order_means_nothing(session_factory, plan):
    execute(plan, session_factory, StepAgent(lambda run: list(reversed(healthy(run)))))
    for run in runs(session_factory):
        assert [row.sequence_number for row in events(session_factory, run.run_id, AGENT)] == [1, 2, 3, 4, 5, 6]
        assert run.completeness == "COMPLETE"


def test_the_types_are_a_closed_list():
    assert {item.value for item in ALLOWED_STEP_TYPES} == {item.value for item in EventType} - REFUSED_TYPES
    assert len(ALLOWED_STEP_TYPES) == 22


@pytest.mark.parametrize("name", sorted(REFUSED_TYPES))
def test_a_type_that_is_not_an_agent_step_is_refused(session_factory, plan, name):
    refused(plan, session_factory, with_first(event_type=name), "EVENT_TYPE_NOT_ALLOWED")


@pytest.mark.parametrize("name", ["made_up", "", None, 7, ["tool_called"], "demo.x\n"])
def test_a_name_that_is_no_event_type_is_refused(session_factory, plan, name):
    refused(plan, session_factory, with_first(event_type=name), "EVENT_TYPE_NOT_ALLOWED")


def test_a_namespaced_type_is_stored_and_feeds_nothing(session_factory, plan):
    def build(run):
        return [*healthy(run), step(f"{run.run_id[:20]}-u", "demo.step", 7, {"x": 1})]
    execute(plan, session_factory, StepAgent(build))
    for run in runs(session_factory):
        last = events(session_factory, run.run_id, AGENT)[-1]
        assert (last.event_type, last.registration) == ("demo.step", "UNREGISTERED")
        assert run.completeness == "COMPLETE"
    assert ("EVENT_UNREGISTERED", "NAMESPACED_TYPE", "storage") in gap_rows(session_factory)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "run-x"), ("producer_id", "worker"), ("producer_id", "agent:x"),
        ("evidence_basis", "OBSERVED"), ("system_id", "mine"), ("system_version", "9"),
        ("schema_version", "1.0"), ("trace_id", "0" * 32),
    ],
)
def test_a_field_the_platform_sets_cannot_be_overruled(session_factory, plan, field, value):
    message = refused(plan, session_factory, with_first(**{field: value}), "FIELD_SET_BY_PLATFORM")
    assert field in message
    assert str(value) not in message


def test_the_same_value_or_null_is_accepted(session_factory, plan):
    def build(run):
        return [
            {**item, "run_id": run.run_id, "producer_id": run.producer_id, "evidence_basis": "CLAIMED",
             "schema_version": run.schema_version, "trace_id": None}
            for item in healthy(run)
        ]
    execute(plan, session_factory, StepAgent(build))
    assert {row.completeness for row in runs(session_factory)} == {"COMPLETE"}


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"surprise": 1}, "UNKNOWN_FIELD"),
        ({"step_id": "s"}, "UNKNOWN_FIELD"),
        ({"event_id": "DROP"}, "INVALID_ENVELOPE"),
        ({"event_id": "x" * 65}, "INVALID_ENVELOPE"),
        ({"event_id": "a\x00b"}, "INVALID_ENVELOPE"),
        ({"event_id": "a\ud800"}, "INVALID_ENVELOPE"),
        ({"event_id": 5}, "INVALID_ENVELOPE"),
        ({"sequence_number": "DROP"}, "INVALID_ENVELOPE"),
        ({"sequence_number": "1"}, "INVALID_ENVELOPE"),
        ({"sequence_number": True}, "INVALID_ENVELOPE"),
        ({"sequence_number": -1}, "INVALID_ENVELOPE"),
        ({"sequence_number": 2**31}, "INVALID_ENVELOPE"),
        ({"timestamp": "DROP"}, "INVALID_ENVELOPE"),
        ({"timestamp": 1700000000}, "INVALID_ENVELOPE"),
        ({"timestamp": "2026-03-01T09:00:00"}, "INVALID_ENVELOPE"),
        ({"timestamp": "0001-01-01T00:00:00+14:00"}, "INVALID_ENVELOPE"),
        ({"derived_from": ["a", "a"]}, "INVALID_ENVELOPE"),
        ({"derived_from": "a"}, "INVALID_ENVELOPE"),
        ({"payload": {"model_id": "m"}}, "SCHEMA_VALIDATION_ERROR"),
        ({"payload": None}, "SCHEMA_VALIDATION_ERROR"),
        ({"payload": [1]}, "INVALID_ENVELOPE"),
        ({"payload": {"model_id": "m", "output_id": "o", "metadata": {"x": float("nan")}}}, "INVALID_JSON"),
        ({"parent_event_id": "nowhere"}, "PARENT_NOT_FOUND"),
        ({"parent_event_id": 5}, "INVALID_ENVELOPE"),
    ],
)
def test_one_bad_event_fails_the_run_and_nothing_is_stored(session_factory, plan, changes, code):
    message = refused(plan, session_factory, with_first(**changes), code)
    assert "nowhere" not in message and "surprise" not in message


@pytest.mark.parametrize("entry", ["text", None, 5, []])
def test_an_entry_that_is_no_object_is_refused(session_factory, plan, entry):
    refused(plan, session_factory, lambda run: [*healthy(run), entry], "NOT_A_JSON_OBJECT")


def test_parents_in_a_circle_are_refused(session_factory, plan):
    def build(run):
        return [model("a" + run.run_id[:20], 1, parent_event_id="b" + run.run_id[:20]),
                model("b" + run.run_id[:20], 2, parent_event_id="a" + run.run_id[:20])]
    refused(plan, session_factory, build, "PARENT_CYCLE")


@pytest.mark.parametrize("suffix", ["started", "final"])
def test_the_ids_of_the_lifecycle_events_are_reserved(session_factory, plan, suffix):
    refused(plan, session_factory, lambda run: [model(f"{run.run_id}:{suffix}", 1)], "EVENT_ID_REUSED")


def test_an_event_id_of_another_run_is_refused(session_factory, plan):
    agent = StepAgent(lambda run: [model("shared", 1)])
    with pytest.raises(EvaluationExecutionError) as caught:
        execute(plan, session_factory, agent)
    assert caught.value.stop_reason is StopReason.INVALID_OUTPUT
    assert "shared" not in str(caught.value)
    second, first = sorted(runs(session_factory), key=lambda row: row.status, reverse=True)
    assert (first.status, second.status) == ("completed", "failed")
    assert events(session_factory, second.run_id, AGENT) == []
    assert ("EVENT_REFUSED", "EVENT_ID_REUSED", "agent_output") in gap_rows(session_factory)


def test_the_same_event_twice_is_stored_once_and_two_contents_are_refused(session_factory, plan):
    execute(plan, session_factory, StepAgent(lambda run: healthy(run) + healthy(run)))
    assert {len(events(session_factory, run.run_id, AGENT)) for run in runs(session_factory)} == {6}


def test_one_id_with_two_contents_is_refused(session_factory, plan):
    refused(
        plan, session_factory,
        lambda run: [model("a" + run.run_id[:20], 1), model("a" + run.run_id[:20], 1, name="m-2")],
        "EVENT_ID_REUSED",
    )


def test_a_missing_and_a_repeated_number_are_kept_and_marked(session_factory, plan):
    def missing(run):
        return [item for item in healthy(run) if item["sequence_number"] != 4 and item["sequence_number"] < 5]

    def gap_at_two(run):
        r = run.run_id[:20]
        return [model(f"{r}-a", 1), model(f"{r}-b", 3)]

    def repeated(run):
        r = run.run_id[:20]
        return [model(f"{r}-a", 1), model(f"{r}-b", 1)]

    for name, build, expected in (("e1", missing, "COMPLETE"), ("e2", gap_at_two, "INCOMPLETE"), ("e3", repeated, "CONTRADICTORY")):
        agent = StepAgent(build)
        execute(plan, session_factory, agent, name)
        ids = {run.run_id for run in agent.runs}
        assert {run.completeness for run in runs(session_factory) if run.run_id in ids} == {expected}


def test_the_largest_number_is_judged_without_counting_to_it(session_factory, plan):
    execute(plan, session_factory, StepAgent(lambda run: [model("z" + run.run_id[:20], 2**31 - 1)]))
    assert {run.completeness for run in runs(session_factory)} == {"INCOMPLETE"}


def test_a_time_outside_the_run_is_kept_and_leaves_a_gap(session_factory, plan):
    sent = {}

    def build(run):
        base = runs(session_factory)[-1].started_at
        tolerance = TIME_TOLERANCE
        times = (base - tolerance - timedelta(seconds=1), base - tolerance, base + tolerance,
                 base + timedelta(seconds=1) + tolerance)
        items = []
        for number, moment in enumerate(times, 1):
            event_id = f"{run.run_id[:20]}-{number}"
            sent[event_id] = moment
            items.append(model(event_id, number, timestamp=moment.isoformat() + "+00:00"))
        return items

    execute(plan, session_factory, StepAgent(build))
    found = [row for row in gap_rows(session_factory) if row[2] == "agent_output"]
    assert found == [("FIELD_MISSING", "timestamp.AFTER_ANSWER", "agent_output")] * 4 + [
        ("FIELD_MISSING", "timestamp.BEFORE_REQUEST", "agent_output")] * 4
    with session_factory() as session:
        for event_id, moment in sent.items():
            assert session.get(Event, event_id).occurred_at.replace(tzinfo=None) == moment.replace(tzinfo=None)
    assert {run.completeness for run in runs(session_factory)} == {"COMPLETE"}


def test_an_unknown_time_must_be_declared(session_factory, plan):
    def build(run):
        first, *rest = healthy(run)
        del first["timestamp"]
        first["payload"]["time_basis"] = "UNKNOWN"
        return [first, *rest]
    execute(plan, session_factory, StepAgent(build))
    for run in runs(session_factory):
        first = events(session_factory, run.run_id, AGENT)[0]
        assert first.occurred_at == run.started_at
        assert first.payload["time_basis"] == "UNKNOWN"


def test_events_replace_the_other_lists_and_a_different_count_is_a_gap(session_factory, plan):
    lists = {
        "tool_calls": (AgentToolCall(name="other"),),
        "model_calls": (AgentModelCall(model="other"),),
        "context_resources": ("doc-1",),
        "citations": ("doc-1",),
        "model_name": "other",
    }
    execute(plan, session_factory, StepAgent(**lists))
    for run in runs(session_factory):
        assert [row.event_type for row in events(session_factory, run.run_id, AGENT)] == [
            "model_output", "tool_called", "tool_completed", "model_output", "tool_called", "tool_completed"]
    found = {row for row in gap_rows(session_factory) if row[0] == "TOTALS_MISMATCH"}
    assert found == {
        ("TOTALS_MISMATCH", code, "agent_output")
        for code in ("TOOL_CALLS_DIFFER", "MODEL_CALLS_DIFFER", "CONTEXT_RESOURCES_DIFFER", "CITATIONS_DIFFER")
    }


def test_equal_counts_leave_no_gap(session_factory, plan):
    execute(plan, session_factory, StepAgent(
        tool_calls=(AgentToolCall(name="a"),) * 2, model_calls=(AgentModelCall(model="m"),) * 2))
    assert not [row for row in gap_rows(session_factory) if row[0] == "TOTALS_MISMATCH"]


def test_an_empty_list_is_present_and_replaces_everything(session_factory, plan):
    execute(plan, session_factory, StepAgent(lambda run: [], tool_calls=(AgentToolCall(name="a"),)))
    for run in runs(session_factory):
        stored = events(session_factory, run.run_id)
        assert [row.event_type for row in stored] == ["run_started", "answer_generated", "run_completed"]
        assert stored[1].parent_event_id == stored[0].event_id
        assert stored[2].payload["last_sequence"] == {"worker": 3, AGENT: 0}
        assert stored[2].payload["unknown_fields"] == ["answering_models"]
    assert ("TOTALS_MISMATCH", "TOOL_CALLS_DIFFER", "agent_output") in gap_rows(session_factory)


@pytest.mark.parametrize(
    ("limits", "code"),
    [({"max_events": 3}, "EVENT_LIMIT_EXCEEDED"), ({"max_payload_bytes": 20}, "PAYLOAD_LIMIT_EXCEEDED")],
)
def test_the_profile_limits_hold_for_step_events(session_factory, plan, limits, code):
    with session_factory() as session:
        for version in ("v1", "v2"):
            AgentProfileRepository(session).create(
                version, AgentProfile(profile_version="1", visibility_level="V3", limits=limits))
    refused(plan, session_factory, healthy, code)
    (run,) = runs(session_factory)
    assert (run.completeness, run.events_refused_by_limit) == ("INCOMPLETE", True)


def test_plan_memory_and_dependencies_survive(session_factory, plan):
    def build(run):
        r = run.run_id[:20]
        return [
            step(f"{r}-p", "plan_created", 1, {"plan_id": "p", "steps": [{"step_id": "1", "description": "d"}]}),
            step(f"{r}-r", "memory_read", 2, {"memory_key": "k", "source": "s", "age_seconds": 3, "found": True}, derived_from=[]),
            model(f"{r}-m", 3, derived_from=[f"{r}-r", "elsewhere"]),
        ]
    execute(plan, session_factory, StepAgent(build))
    run = runs(session_factory)[0]
    found = event_dependencies(events(session_factory, run.run_id, AGENT))
    assert [(link.event_id[-1], link.source_event_id[-1]) for link in found.links] == [("m", "r")]
    assert [link.source_event_id for link in found.not_found] == ["elsewhere"]
    assert (len(found.used_nothing), len(found.not_reported)) == (1, 1)


def test_an_agent_that_does_not_take_the_run_context_is_called_as_before(session_factory, plan):
    class Old:
        def invoke(self, *, agent_id, agent_version_id, agent_version, question):
            return AgentAnswer(content="4", latency_ms=1, model_name="m")
    execute(plan, session_factory, Old())
    for run in runs(session_factory):
        assert [row.event_type for row in events(session_factory, run.run_id, AGENT)] == ["model_output"]


def test_a_refusal_prints_no_content(session_factory, plan):
    def build(run):
        item = called("s" + run.run_id[:20], 1, "c", {"secret": "SECRET"})
        item["payload"]["tool_name"] = 5
        return [item, completed("d" + run.run_id[:20], 2, "c", "SECRET")]
    assert "SECRET" not in refused(plan, session_factory, build, "SCHEMA_VALIDATION_ERROR")
