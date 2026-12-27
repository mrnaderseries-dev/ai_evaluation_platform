from __future__ import annotations

import dataclasses

import pytest

from ai_eval_platform.evaluation.metric_semantics import (
    METRIC_SEMANTICS,
    METRIC_SCALES,
    MetricSemantics,
    semantics_for,
)

EXPECTED_SCALES = {
    "exact_match": "binary",
    "tool_usage": "binary",
    "groundedness": "bounded_continuous",
    "semantic_similarity": "bounded_continuous",
    "retrieval": "bounded_continuous",
    "citation": "bounded_continuous",
    "latency": "unbounded",
    "claim_support": "unbounded",
    "expected_actions": "binary",
    "answer_text": "binary",
}


def test_every_registered_metric_declares_its_scale():
    assert {name: s.scale for name, s in METRIC_SEMANTICS.items()} == EXPECTED_SCALES


def test_the_scale_vocabulary_is_closed():
    assert METRIC_SCALES == ("binary", "bounded_continuous", "unbounded")
    assert all(s.scale in METRIC_SCALES for s in METRIC_SEMANTICS.values())


def test_the_scale_has_no_default_so_it_cannot_be_inferred():
    field = {f.name: f for f in dataclasses.fields(MetricSemantics)}["scale"]

    assert field.default is dataclasses.MISSING
    assert field.default_factory is dataclasses.MISSING


@pytest.mark.parametrize("name", sorted(EXPECTED_SCALES))
def test_scale_is_consistent_with_bounds_and_score(name):
    semantics = semantics_for(name)

    if semantics.scale == "unbounded":
        assert not semantics.has_declared_bounds
        assert not semantics.is_score
    else:
        assert semantics.has_declared_bounds
        assert semantics.is_score


def test_binary_metrics_are_declared_on_the_unit_interval():
    for semantics in METRIC_SEMANTICS.values():
        if semantics.scale == "binary":
            assert (semantics.lower_bound, semantics.upper_bound) == (0.0, 1.0)


def test_an_unknown_scale_is_refused():
    with pytest.raises(ValueError):
        MetricSemantics(
            metric_name="x",
            unit="ratio",
            is_score=True,
            direction="higher_is_better",
            lower_bound=0.0,
            upper_bound=1.0,
            scale="ordinal",
        )
