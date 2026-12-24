"""ToolUsage regression tests for the P0-1 release-integrity defect.

The evaluator used to treat "no required tools and no forbidden tools" as a
pass, which made every plan-driven ``tool_usage`` evaluation score 1.0 even
when the agent called nothing. These tests pin the fail-closed contract:
missing expectations are unavailable, declared expectations are enforced, and
tool arguments are never invented as expectations.
"""

from __future__ import annotations

from ai_eval_platform.evaluation.domain import (
    EvaluationContext,
    EvaluationCriteria,
    EvaluationStatus,
    EvaluationTarget,
    ToolCall,
)
from ai_eval_platform.evaluation.evaluators.tool_usage import ToolUsageEvaluator
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.storage.models import EvaluationCase


def target(
    calls: tuple[ToolCall, ...] = (),
    *,
    required: tuple[str, ...] = (),
    forbidden: tuple[str, ...] = (),
    expected_arguments: dict[str, dict] | None = None,
    use_criteria: bool = True,
) -> EvaluationTarget:
    criteria = (
        EvaluationCriteria(
            expected_output="answer",
            required_tools=required,
            forbidden_tools=forbidden,
            expected_arguments=expected_arguments or {},
        )
        if use_criteria
        else None
    )

    return EvaluationTarget(
        run_id="run-1",
        context=EvaluationContext(output="answer", tool_calls=calls),
        criteria=criteria,
    )


def evaluate(
    calls=(),
    *,
    required=(),
    forbidden=(),
    expected_arguments=None,
    use_criteria=True,
):
    return ToolUsageEvaluator().evaluate(
        target(
            calls,
            required=required,
            forbidden=forbidden,
            expected_arguments=expected_arguments,
            use_criteria=use_criteria,
        )
    )


def test_empty_criteria_and_zero_calls_are_unavailable_not_a_pass():
    result = evaluate()

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.score is None
    assert result.passed is None
    assert result.metadata["tool_expectations_declared"] is False


def test_empty_criteria_with_one_successful_call_is_still_unavailable():
    result = evaluate((ToolCall(name="search", arguments={"q": "x"}),))

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.score is None
    assert result.passed is None


def test_absent_criteria_are_unavailable():
    result = evaluate(use_criteria=False)

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.passed is None


def test_required_tool_called_correctly_passes():
    result = evaluate(
        (ToolCall(name="search", arguments={"q": "x"}, result="ok"),),
        required=("search",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True
    assert result.score == 1.0


def test_required_tool_not_called_fails():
    result = evaluate((), required=("search",))

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is False
    assert result.score == 0.0
    assert "search" in (result.feedback or "")


def test_forbidden_tool_called_fails():
    result = evaluate(
        (ToolCall(name="delete_database", arguments={}),),
        required=("search",),
        forbidden=("delete_database",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is False
    assert "delete_database" in (result.feedback or "")


def test_unrelated_tool_does_not_fail_a_declared_requirement():
    result = evaluate(
        (
            ToolCall(name="search", arguments={"q": "x"}, result="ok"),
            ToolCall(name="calculator", arguments={"expr": "1+1"}, result=2),
        ),
        required=("search",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True


def test_a_required_tool_that_errored_did_not_succeed():
    result = evaluate(
        (ToolCall(name="search", arguments={"q": "x"}, error="timeout"),),
        required=("search",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is False
    assert "errored" in (result.feedback or "")


def test_multiple_required_tools_with_only_some_executed_fails():
    result = evaluate(
        (ToolCall(name="search", arguments={}, result="ok"),),
        required=("search", "calculator"),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is False
    assert "calculator" in (result.feedback or "")


def test_valid_populated_criteria_continue_to_work():
    result = evaluate(
        (
            ToolCall(name="search", arguments={"q": "x"}, result="ok"),
            ToolCall(name="fetch", arguments={"url": "u"}, result="body"),
        ),
        required=("search", "fetch"),
        forbidden=("delete_database",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True
    assert result.score == 1.0


def test_arguments_are_not_inferred_as_expectations():
    """Observed arguments alone are never treated as expectations."""

    result = evaluate(
        (ToolCall(name="search", arguments={"unexpected": "value"}, result="ok"),),
        required=("search",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True


def test_expected_arguments_must_match_the_successful_call():
    result = evaluate(
        (ToolCall(name="search", arguments={"q": "wrong"}, result="ok"),),
        required=("search",),
        expected_arguments={"search": {"q": "expected"}},
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is False
    assert result.score == 0.0
    assert result.metadata["argument_mismatch_tools"] == ["search"]


def test_expected_arguments_are_a_subset_match():
    result = evaluate(
        (
            ToolCall(
                name="search",
                arguments={"q": "expected", "limit": 5},
                result="ok",
            ),
        ),
        required=("search",),
        expected_arguments={"search": {"q": "expected"}},
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True


def test_an_errored_call_cannot_satisfy_expected_arguments():
    result = evaluate(
        (
            ToolCall(
                name="search",
                arguments={"q": "expected"},
                error="timeout",
            ),
        ),
        required=("search",),
        expected_arguments={"search": {"q": "expected"}},
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is False


def test_a_later_successful_retry_satisfies_the_requirement():
    result = evaluate(
        (
            ToolCall(name="search", arguments={"q": "x"}, error="timeout"),
            ToolCall(name="search", arguments={"q": "x"}, result="ok"),
        ),
        required=("search",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True


def test_repeated_successful_calls_are_not_counted_as_separate_actions():
    result = evaluate(
        (
            ToolCall(name="search", arguments={"q": "x"}, result="ok"),
            ToolCall(name="search", arguments={"q": "x"}, result="ok"),
        ),
        required=("search",),
    )

    assert result.status is EvaluationStatus.SUCCESS
    assert result.passed is True
    assert result.value == 1.0


def test_expected_arguments_for_a_non_required_tool_are_invalid():
    result = evaluate(
        (ToolCall(name="search", arguments={"q": "x"}, result="ok"),),
        required=("search",),
        expected_arguments={"fetch": {"url": "u"}},
    )

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.passed is None
    assert result.metadata["tool_expectations_valid"] is False


def test_a_tool_cannot_be_both_required_and_forbidden():
    result = evaluate(
        (ToolCall(name="search", arguments={}, result="ok"),),
        required=("search",),
        forbidden=("search",),
    )

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.passed is None
    assert result.metadata["tool_expectations_valid"] is False


def test_case_metadata_does_not_fabricate_tool_expectations():
    """Free-form case metadata is not a tool-expectation contract."""

    case = EvaluationCase(
        case_id="case-1",
        dataset_version_id="dsv-1",
        question="Use the tool",
        expected_answer="done",
        metadata_json={"required_tools": ["search"]},
    )
    criteria = EvaluationTargetBuilder.criteria_from_case(case)

    assert criteria.required_tools == ()
    assert criteria.forbidden_tools == ()

    result = ToolUsageEvaluator().evaluate(
        EvaluationTarget(
            run_id="run-1",
            context=EvaluationContext(
                output="done",
                tool_calls=(ToolCall(name="search", arguments={}, result="ok"),),
            ),
            criteria=criteria,
        )
    )

    assert result.status is EvaluationStatus.UNAVAILABLE
    assert result.passed is None
