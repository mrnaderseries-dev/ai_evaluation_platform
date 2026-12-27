"""The metric registry must be derived from the evaluators, never hand-listed."""

from __future__ import annotations

import pytest

from ai_eval_platform.evaluation.metrics import (
    EVALUATOR_TYPES,
    RESOLVABLE_METRIC_NAMES,
    require_resolvable,
    unresolvable,
)

#: The vocabulary the evaluation layer is known to be able to emit. Adding an
#: evaluator widens this set; removing one breaks this assertion on purpose.
KNOWN_METRICS = {
    "exact_match",
    "latency",
    "tool_usage",
    "retrieval",
    "citation",
    "semantic_similarity",
    "groundedness",
    "claim_support",
    "expected_actions",
    "answer_text",
}


def test_registry_is_exactly_the_evaluator_metric_names() -> None:
    assert RESOLVABLE_METRIC_NAMES == {
        evaluator_type.metric_name for evaluator_type in EVALUATOR_TYPES
    }


def test_evaluator_metric_names_are_unique_and_non_empty() -> None:
    names = [evaluator_type.metric_name for evaluator_type in EVALUATOR_TYPES]

    assert all(name.strip() for name in names)
    assert len(names) == len(set(names))


def test_every_shipped_evaluator_is_registered() -> None:
    assert KNOWN_METRICS.issubset(RESOLVABLE_METRIC_NAMES)
    assert len(EVALUATOR_TYPES) >= 7


def test_unresolvable_reports_only_unknown_names() -> None:
    assert unresolvable(RESOLVABLE_METRIC_NAMES) == ()
    assert unresolvable(["ndcg", "exact_match", "ndcg"]) == ("ndcg",)
    assert unresolvable([]) == ()


def test_require_resolvable_accepts_the_registered_vocabulary() -> None:
    require_resolvable(sorted(RESOLVABLE_METRIC_NAMES), source="test")


def test_require_resolvable_rejects_a_name_nothing_produces() -> None:
    with pytest.raises(ValueError) as excinfo:
        require_resolvable(("exact_match", "ndcg"), source="planning")

    message = str(excinfo.value)
    assert "ndcg" in message
    assert "planning" in message
    assert "exact_match" not in message.split("Registered metrics:")[0]
