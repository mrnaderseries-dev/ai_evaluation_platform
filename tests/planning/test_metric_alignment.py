"""Planning may only require metrics the evaluation layer can produce.

``required_metrics`` becomes ``ExpectedComponent.required_metric_names`` in the
Expected Evaluation Matrix and an eligibility constraint in the dataset
matcher. A name no evaluator emits can never appear in an
``EvaluationResult.metric_name`` row, so the declaration is unsatisfiable and a
dataset has to claim coverage of something nobody measures.
"""

from __future__ import annotations

from ai_eval_platform.evaluation.metrics import (
    RESOLVABLE_METRIC_NAMES,
    unresolvable,
)
from ai_eval_platform.planning.strategies import (
    AGENTIC_RAG_CHANGE_REQUIREMENTS,
    AGENTIC_RAG_REQUIREMENT_METRICS,
    MULTI_STEP_TOOL_CHANGE_REQUIREMENTS,
    MULTI_STEP_TOOL_REQUIREMENT_METRICS,
)

#: Requirement types that existed before the alignment fix. The vocabulary of
#: *metrics* was corrected; the vocabulary of *requirement types* was not, so a
#: requirement type may not disappear as a side effect.
KNOWN_AGENTIC_REQUIREMENT_TYPES = {
    "retrieval_recall",
    "retrieval_quality",
    "retrieval_correctness",
    "retrieval_latency",
    "ranking_quality",
    "semantic_matching",
    "context_coverage",
    "groundedness",
    "answer_correctness",
    "answer_quality",
    "abstention",
    "latency",
    "token_cost",
    "availability",
}

KNOWN_MULTI_STEP_REQUIREMENT_TYPES = {
    "task_decomposition",
    "instruction_following",
    "final_answer_correctness",
    "tool_selection",
    "tool_argument_correctness",
    "tool_execution_correctness",
    "tool_safety",
    "multi_step_execution",
    "state_management",
    "failure_recovery",
    "context_preservation",
}


def _declared(metrics_by_type) -> set[str]:
    return {
        metric
        for metrics in metrics_by_type.values()
        for metric in metrics
    }


def test_agentic_declared_metrics_are_producible() -> None:
    declared = _declared(AGENTIC_RAG_REQUIREMENT_METRICS)

    assert unresolvable(declared) == (), (
        "AGENTIC_RAG_REQUIREMENT_METRICS declares metric(s) no evaluator "
        f"produces: {unresolvable(declared)}. Registered metrics: "
        f"{sorted(RESOLVABLE_METRIC_NAMES)}."
    )


def test_multi_step_declared_metrics_are_producible() -> None:
    declared = _declared(MULTI_STEP_TOOL_REQUIREMENT_METRICS)

    assert unresolvable(declared) == (), (
        "MULTI_STEP_TOOL_REQUIREMENT_METRICS declares metric(s) no evaluator "
        f"produces: {unresolvable(declared)}. Registered metrics: "
        f"{sorted(RESOLVABLE_METRIC_NAMES)}."
    )


def test_requirement_types_are_preserved() -> None:
    """Trimming metrics must not silently drop requirement types."""
    assert set(AGENTIC_RAG_REQUIREMENT_METRICS) == (
        KNOWN_AGENTIC_REQUIREMENT_TYPES
    )
    assert set(MULTI_STEP_TOOL_REQUIREMENT_METRICS) == (
        KNOWN_MULTI_STEP_REQUIREMENT_TYPES
    )


def test_every_reachable_requirement_type_has_a_metrics_entry() -> None:
    """``MULTI_STEP_TOOL_REQUIREMENT_METRICS[requirement_type]`` is indexed
    directly, so a change type pointing at a missing key would raise."""
    reachable_multi_step = {
        requirement_type
        for types in MULTI_STEP_TOOL_CHANGE_REQUIREMENTS.values()
        for requirement_type in types
    }
    assert reachable_multi_step <= set(MULTI_STEP_TOOL_REQUIREMENT_METRICS)

    reachable_agentic = {
        requirement_type
        for types in AGENTIC_RAG_CHANGE_REQUIREMENTS.values()
        for requirement_type in types
    }
    assert reachable_agentic <= set(AGENTIC_RAG_REQUIREMENT_METRICS)


def test_producible_metrics_are_actually_used() -> None:
    """The alignment must not empty the declaration out entirely: at least the
    metrics the platform really computes have to stay required somewhere."""
    declared = _declared(AGENTIC_RAG_REQUIREMENT_METRICS) | _declared(
        MULTI_STEP_TOOL_REQUIREMENT_METRICS
    )

    assert declared == {
        "exact_match",
        "latency",
        "retrieval",
        "semantic_similarity",
        "groundedness",
        "citation",
        "tool_usage",
    }
