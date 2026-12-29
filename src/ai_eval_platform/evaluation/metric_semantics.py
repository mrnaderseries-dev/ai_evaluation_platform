"""What each metric actually *means* — unit, direction, and whether it is a score.

A threshold is only a gate if the number it is compared against can be read the
same way an operator reads the threshold. Two evaluators in this platform do not
produce a bounded score:

* ``LatencyEvaluator`` records milliseconds, and lower is better;
* ``CitationEvaluator`` and ``RetrievalEvaluator`` record a *count* in ``value``
  alongside a ratio in ``score``;
* ``ToolUsageEvaluator`` records a tool count in ``value`` and 1.0/0.0 in
  ``score`` when the case declares required/forbidden tools.

Before this registry, ``PolicyRules.metric_thresholds`` accepted any name in
``[0, 1]`` and compared it against ``metrics["value"]`` — so a ``latency``
threshold of ``0.5`` looked like a 500 ms budget, was silently compared against
a *millisecond* mean far above it, and could never block. That is a gate that
does not exist while appearing to.

This module is deliberately pure: no evaluator imports, no I/O, no storage. It
is the vocabulary :mod:`ai_eval_platform.policy.engine` reads, so the policy can
reject a threshold it cannot enforce instead of accepting a no-op. The mapping
is checked against the registered evaluator classes by
``evaluation.metrics.metrics_without_semantics`` and its test, so a new
evaluator cannot be added without declaring what its number means.

Nothing here chooses a threshold value: it only says which metric *can* carry
one, in which direction, and which persisted field is the comparable number.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Literal

from ai_eval_platform.schemas.events.common import EventType

Direction = Literal["higher_is_better", "lower_is_better"]

#: Which persisted column carries the number a threshold should compare against.
ComparableField = Literal["score", "value"]

Scale = Literal["binary", "bounded_continuous", "unbounded"]

METRIC_SCALES: tuple[str, ...] = ("binary", "bounded_continuous", "unbounded")


@dataclass(frozen=True)
class MetricSemantics:
    """The declared meaning of one metric's number."""

    metric_name: str
    #: Human-readable unit, used verbatim in configuration errors.
    unit: str
    #: Whether the metric is a bounded score a threshold within its declared bounds can gate.
    is_score: bool
    direction: Direction
    lower_bound: float | None
    upper_bound: float | None
    scale: Scale
    #: The persisted field that carries the comparable number.
    comparable_field: ComparableField = "score"
    #: One sentence stating what the number is, for operator-facing errors.
    description: str = ""

    def __post_init__(self) -> None:
        if self.scale not in METRIC_SCALES:
            raise ValueError(
                f"metric '{self.metric_name}' declares unknown scale "
                f"{self.scale!r}; expected one of {', '.join(METRIC_SCALES)}"
            )

    @property
    def gated_by_score_threshold(self) -> bool:
        return self.is_score

    @property
    def has_declared_bounds(self) -> bool:
        return self.lower_bound is not None and self.upper_bound is not None

    @property
    def bounds_text(self) -> str:
        if not self.has_declared_bounds:
            return "unbounded"
        return f"[{self.lower_bound:g}, {self.upper_bound:g}]"

    def contains(self, value: object) -> bool:
        if not self.has_declared_bounds:
            return False
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        number = float(value)
        if not isfinite(number):
            return False
        return self.lower_bound <= number <= self.upper_bound

    def describe(self) -> str:
        bounds = self.bounds_text
        return (
            f"'{self.metric_name}' is measured in {self.unit} {bounds} with "
            f"direction {self.direction}"
            + (f"; {self.description}" if self.description else "")
        )


#: The metric vocabulary the platform can actually produce, with its meaning.
#:
#: Ordering is irrelevant here (lookups are by name), but the set must match
#: ``evaluation.metrics.RESOLVABLE_METRIC_NAMES`` exactly — a test asserts both
#: directions so neither can drift.
METRIC_SEMANTICS: dict[str, MetricSemantics] = {
    "exact_match": MetricSemantics(
        metric_name="exact_match",
        unit="ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="binary",
        comparable_field="score",
        description=(
            "1.0 when the answer matches the expected answer after "
            "order-sensitive normalization: Unicode NFKC, case folding, "
            "whitespace collapsing, and stripping leading and trailing "
            "punctuation only."
        ),
    ),
    "groundedness": MetricSemantics(
        metric_name="groundedness",
        unit="ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="bounded_continuous",
        comparable_field="score",
        description="Share of the answer the retrieved context supports.",
    ),
    "semantic_similarity": MetricSemantics(
        metric_name="semantic_similarity",
        unit="cosine similarity",
        is_score=True,
        direction="higher_is_better",
        lower_bound=-1.0,
        upper_bound=1.0,
        scale="bounded_continuous",
        comparable_field="score",
        description=(
            "Raw cosine similarity of the answer and reference embeddings; "
            "negative values are valid measurements."
        ),
    ),
    "retrieval": MetricSemantics(
        metric_name="retrieval",
        unit="recall ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="bounded_continuous",
        comparable_field="score",
        description=(
            "Recall of the expected context sources. A row whose case declares "
            "no expected sources carries a retrieval *count* in value and no "
            "score, so it is not a measurement of this ratio."
        ),
    ),
    "citation": MetricSemantics(
        metric_name="citation",
        unit="ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="bounded_continuous",
        comparable_field="score",
        description=(
            "Share of citations whose source is one of the retrieved context "
            "resources; the raw count is recorded in value and is not a score."
        ),
    ),
    "tool_usage": MetricSemantics(
        metric_name="tool_usage",
        unit="pass ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="binary",
        comparable_field="score",
        description=(
            "1.0 when the required tools were used and no forbidden tool was; "
            "the distinct-tool count is recorded in value and is not a score."
        ),
    ),
    "latency": MetricSemantics(
        metric_name="latency",
        unit="milliseconds",
        is_score=False,
        direction="lower_is_better",
        lower_bound=0.0,
        upper_bound=None,
        scale="unbounded",
        comparable_field="value",
        description=(
            "Observed end-to-end latency in milliseconds; a bounded-score "
            "threshold cannot express a millisecond budget."
        ),
    ),
    "claim_support": MetricSemantics(
        metric_name="claim_support",
        unit="per-claim verdicts",
        is_score=False,
        direction="higher_is_better",
        lower_bound=None,
        upper_bound=None,
        scale="unbounded",
        comparable_field="value",
        description=(
            "Per-claim support verdicts of an unvalidated judge, stored in the "
            "result payload; the row carries no score, value or pass verdict, "
            "so no threshold can gate it."
        ),
    ),
    "expected_actions": MetricSemantics(
        metric_name="expected_actions",
        unit="pass ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="binary",
        comparable_field="score",
        description=(
            "1.0 when the successful writes that the agent reported are exactly "
            "the declared ones; the real state of the changed system is not read."
        ),
    ),
    "answer_text": MetricSemantics(
        metric_name="answer_text",
        unit="pass ratio",
        is_score=True,
        direction="higher_is_better",
        lower_bound=0.0,
        upper_bound=1.0,
        scale="binary",
        comparable_field="score",
        description=(
            "1.0 when the answer holds every required text and no forbidden text."
        ),
    ),
}


def semantics_for(metric_name: str) -> MetricSemantics | None:
    """The declared meaning of ``metric_name``, or ``None`` if unregistered."""
    if not isinstance(metric_name, str):
        return None
    return METRIC_SEMANTICS.get(metric_name.strip())


def registered_metric_names() -> frozenset[str]:
    return frozenset(METRIC_SEMANTICS)


def score_metric_names() -> frozenset[str]:
    """The metrics a threshold within their declared bounds can actually gate."""
    return frozenset(
        name for name, semantics in METRIC_SEMANTICS.items() if semantics.is_score
    )


def is_score_metric(metric_name: str) -> bool:
    semantics = semantics_for(metric_name)
    return semantics is not None and semantics.is_score


def threshold_rejection_reason(metric_name: str) -> str | None:
    """Why ``metric_name`` cannot carry a score threshold, or ``None`` if it can.

    Returned instead of raising so callers (policy validation, environment
    parsing, planners) can attach the explanation to their own error type.
    """
    semantics = semantics_for(metric_name)

    if semantics is None:
        return (
            f"metric '{metric_name}' is not registered in the metric-semantics "
            f"registry; known metrics: {', '.join(sorted(METRIC_SEMANTICS))}."
        )

    if not semantics.is_score:
        return (
            f"metric '{metric_name}' cannot carry a score threshold: "
            + semantics.describe()
            + ". A score threshold within declared bounds would be compared "
            "against that raw value and could never be enforced."
        )

    return None


def value_outside_declared_bounds(metric_name: str, value: object) -> bool:
    semantics = semantics_for(metric_name)

    if semantics is None or not semantics.has_declared_bounds:
        return False

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False

    number = float(value)

    if not isfinite(number):
        return False

    return not semantics.contains(number)


def threshold_bounds_rejection(metric_name: str, threshold: float) -> str | None:
    semantics = semantics_for(metric_name)

    if semantics is None or not semantics.has_declared_bounds:
        return None

    if semantics.contains(threshold):
        return None

    return (
        f"threshold {threshold!r} for metric '{metric_name}' is outside its "
        f"declared bounds {semantics.bounds_text}: a threshold outside those "
        "bounds would look like a gate while never being enforceable."
    )


CASE_OUTCOME_EVIDENCE_METRICS: frozenset[str] = frozenset({"claim_support"})


_NO_EVENTS: frozenset[str] = frozenset()
_TOOL_EVENTS = frozenset({EventType.TOOL_CALLED.value, EventType.TOOL_COMPLETED.value})
_CONTEXT_EVENTS = frozenset({EventType.CONTEXT_ASSEMBLED.value})

EVENTS_READ_BY_METRIC: dict[str, frozenset[str]] = {
    "answer_text": _NO_EVENTS,
    "citation": _CONTEXT_EVENTS,
    "claim_support": _CONTEXT_EVENTS,
    "exact_match": _NO_EVENTS,
    "expected_actions": _TOOL_EVENTS,
    "groundedness": _CONTEXT_EVENTS,
    "latency": _NO_EVENTS,
    "retrieval": _CONTEXT_EVENTS,
    "semantic_similarity": _NO_EVENTS,
    "tool_usage": _TOOL_EVENTS,
}


__all__ = [
    "EVENTS_READ_BY_METRIC",
    "CASE_OUTCOME_EVIDENCE_METRICS",
    "METRIC_SCALES",
    "Scale",
    "METRIC_SEMANTICS",
    "ComparableField",
    "Direction",
    "MetricSemantics",
    "is_score_metric",
    "registered_metric_names",
    "score_metric_names",
    "semantics_for",
    "threshold_bounds_rejection",
    "threshold_rejection_reason",
    "value_outside_declared_bounds",
]
