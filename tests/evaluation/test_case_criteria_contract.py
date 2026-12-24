"""The per-case criteria contract that makes retrieval and tool usage measurable.

Two evaluators refuse to measure when a case declares nothing (``retrieval``
needs expected context sources, ``tool_usage`` needs required/forbidden tools).
That refusal is correct, but a plan cannot satisfy either metric unless the
dataset can declare the expectation. These tests pin the reserved
``evaluation_criteria`` metadata contract: it is the only metadata interpreted,
it is parsed strictly, and it reaches the evaluators through
``criteria_from_case``.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.domain import (
    CASE_CRITERIA_METADATA_KEY,
    ContextSource,
    EvaluationCriteria,
    EvaluationContext,
    EvaluationStatus,
    EvaluationTarget,
    ToolCall,
)
from ai_eval_platform.evaluation.evaluators.retrieval import RetrievalEvaluator
from ai_eval_platform.evaluation.evaluators.tool_usage import ToolUsageEvaluator
from ai_eval_platform.evaluation.target_builder import EvaluationTargetBuilder
from ai_eval_platform.storage.models import EvaluationCase


def case(metadata: object | None = None) -> EvaluationCase:
    return EvaluationCase(
        case_id="case-1",
        dataset_version_id="dsv-1",
        question="What is 2 + 2?",
        expected_answer="4",
        metadata_json=metadata if metadata is not None else {},
    )


def test_no_contract_declares_only_the_expected_answer():
    criteria = EvaluationTargetBuilder.criteria_from_case(case())

    assert criteria.expected_output == "4"
    assert criteria.required_tools == ()
    assert criteria.forbidden_tools == ()
    assert criteria.expected_context_sources == ()
    assert criteria.expected_arguments == {}
    assert criteria.max_latency_ms is None


def test_the_contract_populates_every_declared_field():
    criteria = EvaluationTargetBuilder.criteria_from_case(
        case(
            {
                CASE_CRITERIA_METADATA_KEY: {
                    "required_tools": ["search"],
                    "forbidden_tools": ["delete_database"],
                    "expected_arguments": {"search": {"q": "2+2"}},
                    "max_latency_ms": 1500,
                    "expected_context_sources": ["doc-1"],
                }
            }
        )
    )

    assert criteria.expected_output == "4"
    assert criteria.required_tools == ("search",)
    assert criteria.forbidden_tools == ("delete_database",)
    assert criteria.expected_arguments == {"search": {"q": "2+2"}}
    assert criteria.max_latency_ms == 1500
    assert criteria.expected_context_sources == ("doc-1",)


def test_arbitrary_metadata_keys_remain_ignored():
    criteria = EvaluationTargetBuilder.criteria_from_case(
        case({"required_tools": ["search"], "note": "free form"})
    )

    assert criteria.required_tools == ()
    assert criteria.expected_context_sources == ()


def test_the_contract_must_be_a_mapping():
    with pytest.raises(ValueError, match="must be a mapping"):
        EvaluationCriteria.from_case_metadata(
            {CASE_CRITERIA_METADATA_KEY: ["doc-1"]}
        )


def test_unknown_contract_fields_are_refused():
    with pytest.raises(ValueError, match="unknown fields"):
        EvaluationCriteria.from_case_metadata(
            {CASE_CRITERIA_METADATA_KEY: {"expected_sources": ["doc-1"]}}
        )


@pytest.mark.parametrize("value", [[""], [1], "doc-1", {"doc-1": True}])
def test_expected_context_sources_must_be_non_empty_strings(value):
    with pytest.raises(ValueError):
        EvaluationCriteria.from_case_metadata(
            {CASE_CRITERIA_METADATA_KEY: {"expected_context_sources": value}}
        )


@pytest.mark.parametrize("value", [0, -1, True, 1.5, "1000"])
def test_max_latency_must_be_a_positive_integer(value):
    with pytest.raises(ValueError):
        EvaluationCriteria.from_case_metadata(
            {CASE_CRITERIA_METADATA_KEY: {"max_latency_ms": value}}
        )


def test_expected_arguments_must_map_tools_to_mappings():
    with pytest.raises(ValueError):
        EvaluationCriteria.from_case_metadata(
            {CASE_CRITERIA_METADATA_KEY: {"expected_arguments": {"search": "q"}}}
        )


def _target(criteria: EvaluationCriteria, tools: tuple[ToolCall, ...] = ()):
    context = EvaluationContext(
        output="4",
        tool_calls=tools,
        context_source=ContextSource(source="ctx-1", items=("doc-1",)),
    )
    return EvaluationTarget(run_id="run-1", context=context, criteria=criteria)


def test_declared_context_sources_make_retrieval_measurable():
    criteria = EvaluationTargetBuilder.criteria_from_case(
        case({CASE_CRITERIA_METADATA_KEY: {"expected_context_sources": ["doc-1"]}})
    )
    measurement = RetrievalEvaluator().evaluate(_target(criteria))

    assert measurement.status is EvaluationStatus.SUCCESS
    assert measurement.score == 1.0
    assert measurement.metadata["expected_sources_available"] is True


def test_undeclared_context_sources_keep_retrieval_unavailable():
    criteria = EvaluationTargetBuilder.criteria_from_case(case())
    measurement = RetrievalEvaluator().evaluate(_target(criteria))

    assert measurement.status is EvaluationStatus.UNAVAILABLE
    assert measurement.passed is None


def test_declared_tools_make_tool_usage_a_real_measurement():
    criteria = EvaluationTargetBuilder.criteria_from_case(
        case({CASE_CRITERIA_METADATA_KEY: {"required_tools": ["search"]}})
    )
    measurement = ToolUsageEvaluator().evaluate(
        _target(
            criteria,
            (ToolCall(name="search", arguments={"q": "2+2"}, result="4"),),
        )
    )

    assert measurement.status is EvaluationStatus.SUCCESS
    assert measurement.passed is True
