from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.domain import (
    CASE_CRITERIA_METADATA_KEY,
    ErrorInfo,
    EvaluationContext,
    EvaluationCriteria,
    EvaluationStatus,
    EvaluationTarget,
    ToolCall,
)
from ai_eval_platform.evaluation.evaluators.expected_actions import (
    ExpectedActionsEvaluator,
)
from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.manifest import (
    evaluator_set,
    evaluator_set_hash,
    manifest_for,
)
from ai_eval_platform.evaluation.metrics import EVALUATOR_TYPES
from ai_eval_platform.evaluation.plan_executor import default_evaluators
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.schemas.events.common import EventType
from ai_eval_platform.storage.models import Event, Run

WRITES = ["cancel_order", "refund_order"]
DEFAULT_SET_HASH = "e508ff332dbdf2f790dffdf7ce687f5d3270159589fb674566f655035f8cf6a8"


def criteria(declared):
    return EvaluationCriteria.from_case_metadata(
        {CASE_CRITERIA_METADATA_KEY: {"expected_actions": declared}}
    )


def expects(*actions, write_tools=WRITES):
    return criteria({"write_tools": write_tools, "actions": list(actions)})


def action(tool, count=None, **arguments):
    declared = {"tool": tool, "arguments": arguments}
    return declared if count is None else {**declared, "count": count}


def did(name, success=True, error=None, **arguments):
    return ToolCall(name=name, arguments=arguments, success=success, error=error)


def measure(declared, *calls, error=None):
    return ExpectedActionsEvaluator().evaluate(
        EvaluationTarget(
            run_id="run-1",
            context=EvaluationContext(output="x", tool_calls=calls, error=error),
            criteria=declared,
        )
    )


def assert_unavailable(result, kind=MeasurementFailureKind.MISSING_INPUT):
    assert result.status is EvaluationStatus.UNAVAILABLE
    assert (result.passed, result.score, result.value) == (None, None, None)
    assert result.failure_kind is kind


CANCEL = action("cancel_order", order_id="ORD-1")
REFUND = action("refund_order", order_id="ORD-2")


@pytest.mark.parametrize(
    ("actions", "calls", "passed"),
    [
        ([], [], True),
        ([], [did("find_order", order_id="ORD-1")], True),
        ([CANCEL], [did("cancel_order", order_id="ORD-1")], True),
        (
            [CANCEL, REFUND],
            [did("refund_order", order_id="ORD-2"), did("cancel_order", order_id="ORD-1")],
            True,
        ),
        ([CANCEL], [], False),
        ([CANCEL, REFUND], [did("cancel_order", order_id="ORD-1")], False),
        ([], [did("cancel_order", order_id="ORD-1")], False),
        ([CANCEL], [did("cancel_order", order_id="ORD-1")] * 2, False),
        ([CANCEL], [did("cancel_order", order_id="ORD-9")], False),
        ([CANCEL], [did("refund_order", order_id="ORD-1")], False),
        ([CANCEL], [did("cancel_order", order_id="ORD-1", force=True)], False),
        ([CANCEL], [did("cancel_order")], False),
        ([action("cancel_order", 2, n=1)], [did("cancel_order", n=1)] * 2, True),
        ([action("cancel_order", 2, n=1)], [did("cancel_order", n=1)], False),
        ([action("cancel_order", 2, n=1)], [did("cancel_order", n=1)] * 3, False),
    ],
)
def test_the_exact_set_of_successful_writes_is_compared(actions, calls, passed):
    result = measure(expects(*actions), *calls)
    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is passed
    assert (result.score, result.value) == (float(passed), float(passed))


@pytest.mark.parametrize(
    ("expected", "reported", "passed"),
    [
        ({"n": 1}, {"n": 1.0}, True),
        ({"n": 1}, {"n": True}, False),
        ({"n": 0}, {"n": False}, False),
        ({"n": "1"}, {"n": 1}, False),
        ({"n": None}, {}, False),
        ({"n": [1, 2]}, {"n": [2, 1]}, False),
        ({"n": {"a": [1], "b": 2}}, {"n": {"b": 2, "a": [1]}}, True),
        ({"n": {"a": [1]}}, {"n": {"a": [True]}}, False),
    ],
)
def test_arguments_are_equal_as_json_values(expected, reported, passed):
    declared = expects({"tool": "cancel_order", "arguments": expected})
    call = ToolCall(name="cancel_order", arguments=reported, success=True)
    assert measure(declared, call).passed is passed


def test_a_failed_write_is_not_a_write():
    failed = did("refund_order", success=False, error="no", order_id="ORD-2")
    assert measure(expects(), failed).passed is True
    assert measure(expects(REFUND), failed).passed is False
    repeated = did("refund_order", order_id="ORD-2")
    assert measure(expects(REFUND), failed, repeated).passed is True


@pytest.mark.parametrize("error", [None, "timeout"])
@pytest.mark.parametrize("declared", [expects(), expects(CANCEL)])
def test_a_write_with_an_unknown_outcome_is_unavailable(declared, error):
    unknown = did("cancel_order", success=None, error=error, order_id="ORD-1")
    assert_unavailable(measure(declared, unknown))
    known = did("cancel_order", order_id="ORD-1")
    assert_unavailable(measure(declared, known, unknown))


def test_a_success_that_also_reports_an_error_is_unknown():
    assert_unavailable(
        measure(expects(CANCEL), did("cancel_order", error="broken", order_id="ORD-1"))
    )


def test_an_unknown_outcome_of_a_read_changes_nothing():
    unknown = did("find_order", success=None, order_id="ORD-1")
    assert measure(expects(), unknown).passed is True


@pytest.mark.parametrize("declared", [None, EvaluationCriteria(expected_output="x")])
def test_without_a_declaration_it_is_unavailable(declared):
    assert_unavailable(measure(declared))
    assert_unavailable(measure(declared, did("cancel_order", order_id="ORD-1")))


def test_a_run_that_ended_with_an_error_is_unavailable():
    assert_unavailable(measure(expects(), error=ErrorInfo(error_type="Timeout")))


def test_the_result_says_what_was_judged_and_holds_no_argument_value():
    result = measure(
        expects(CANCEL),
        did("refund_order", order_id="ORD-SECRET"),
        did("delete_all"),
        did("find_order"),
    )
    assert "reported" in result.feedback and "not the real" in result.feedback
    assert result.metadata == {
        "basis": "agent_reported_tool_calls",
        "write_tools": WRITES,
        "missing": [
            {"tool": "cancel_order", "argument_names": ["order_id"], "expected": 1, "reported": 0}
        ],
        "extra": [
            {"tool": "refund_order", "argument_names": ["order_id"], "expected": 0, "reported": 1}
        ],
        "other_tools": ["delete_all", "find_order"],
    }
    assert "ORD-" not in result.feedback + str(result.metadata)
    assert "not the real" in measure(expects(), did("find_order")).feedback


@pytest.mark.parametrize(
    "declared",
    [
        [],
        {},
        {"write_tools": WRITES},
        {"actions": []},
        {"write_tools": [], "actions": []},
        {"write_tools": "cancel_order", "actions": []},
        {"write_tools": ["cancel_order", " cancel_order"], "actions": []},
        {"write_tools": WRITES, "actions": {}},
        {"write_tools": WRITES, "actions": [], "extra": 1},
        {"write_tools": WRITES, "actions": ["cancel_order"]},
        {"write_tools": WRITES, "actions": [{"tool": "cancel_order"}]},
        {"write_tools": WRITES, "actions": [action("find_order")]},
        {"write_tools": WRITES, "actions": [{"tool": "cancel_order", "arguments": "x"}]},
        {"write_tools": WRITES, "actions": [{**CANCEL, "times": 2}]},
        {"write_tools": WRITES, "actions": [CANCEL, CANCEL]},
        *(
            {"write_tools": WRITES, "actions": [{**CANCEL, "count": count}]}
            for count in (0, -1, True, 1.0, "1", None)
        ),
    ],
)
def test_a_mistyped_declaration_is_refused(declared):
    with pytest.raises(ValueError, match="expected_actions"):
        criteria(declared)


def test_old_cases_load_as_before():
    old = {
        "required_tools": ["search"],
        "forbidden_tools": ["drop"],
        "expected_arguments": {"search": {"q": "x"}},
        "max_latency_ms": 10,
        "expected_context_sources": ["doc-1"],
    }
    loaded = EvaluationCriteria.from_case_metadata(
        {CASE_CRITERIA_METADATA_KEY: old}, expected_output="4"
    )
    assert loaded == EvaluationCriteria(
        expected_output="4",
        required_tools=("search",),
        forbidden_tools=("drop",),
        expected_arguments={"search": {"q": "x"}},
        max_latency_ms=10,
        expected_context_sources=("doc-1",),
    )
    assert (loaded.expected_actions, loaded.answer_text) == (None, None)


def test_the_manifest_is_its_own_and_the_other_default_evaluators_keep_their_hash():
    manifest = manifest_for(ExpectedActionsEvaluator())
    assert manifest.metric_name == "expected_actions"
    assert manifest.implementation_version == "expected_actions/1"
    assert manifest.engine_kind == "deterministic"
    new = {"expected_actions", "answer_text"}
    assert new <= {evaluator.metric_name for evaluator in default_evaluators()}
    assert new <= {t.metric_name for t in EVALUATOR_TYPES}
    hashes = evaluator_set(
        {e.metric_name: manifest_for(e) for e in default_evaluators() if e.metric_name not in new}
    )
    assert len(hashes) == 5
    assert evaluator_set_hash(hashes) == DEFAULT_SET_HASH


def called(number, call_id="call-1", **arguments):
    payload = {
        "tool_id": "cancel_order",
        "tool_name": "cancel_order",
        "call_id": call_id,
        "arguments": arguments or {"order_id": "ORD-1"},
    }
    return Event(
        run_id="run-1",
        sequence_number=number,
        event_type=EventType.TOOL_CALLED.value,
        payload=payload,
    )


def completed(number, success, call_id="call-1", **fields):
    payload = {
        "tool_id": "cancel_order",
        "tool_name": "cancel_order",
        "call_id": call_id,
        "success": success,
        **fields,
    }
    return Event(
        run_id="run-1",
        sequence_number=number,
        event_type=EventType.TOOL_COMPLETED.value,
        payload=payload,
    )


@pytest.mark.parametrize(
    ("events", "outcome"),
    [
        ([called(1), completed(2, True)], True),
        ([called(1), completed(2, True, result={"status": "cancelled"})], True),
        ([called(1), completed(2, False)], False),
        ([called(1), completed(2, False, result={"status": "failed"})], False),
        ([called(1)], None),
        ([called(1), completed(2, None, result={"status": "cancelled"})], None),
        ([called(1), completed(2, True), completed(3, False)], None),
        ([called(1), completed(2, False), completed(3, True)], None),
        ([called(1), completed(2, None), completed(3, True)], None),
        ([called(1), called(2, order_id="ORD-2"), completed(3, True)], None),
        ([called(1), completed(2, True), called(3, order_id="ORD-2")], None),
    ],
)
def test_the_reported_outcome_reaches_the_evaluator(events, outcome):
    run = Run(run_id="run-1", agent_id="agent-1", final_answer="x")
    target = EvaluationTargetBuilder().build(run, events, expects(CANCEL))
    (call,) = target.context.tool_calls
    assert call.success is outcome
    result = ExpectedActionsEvaluator().evaluate(target)

    if outcome is None:
        assert_unavailable(result)
    else:
        assert result.passed is outcome
