"""The metric vocabulary this platform can actually produce.

A plan's ``required_metrics`` travels into two places:

* ``planning/dataset_matcher.py`` — a dataset is only eligible for a
  requirement when it declares ``metrics_covered ⊇ required_metrics``;
* ``release/matrix.py::build_expected_matrix`` — the same names are copied onto
  each evaluation component as ``required_metric_names``, i.e. they are recorded
  as work the execution is *expected* to have produced.

If a requirement declares a name that no evaluator can emit, that expectation
can never be satisfied by a real run, and a dataset must claim coverage of a
metric nobody measures. The names are read back from
``EvaluationResult.metric_name`` rows by ``release/service.py`` when it scores a
component, so the only vocabulary that counts is the evaluator vocabulary.

This module is the source of truth for that vocabulary. It is **derived from the
registered evaluator classes** rather than hand-maintained, so adding, renaming
or removing an evaluator changes it automatically. ``tests/planning/
test_metric_alignment.py`` asserts that both planning strategies only declare
names from this set.

It is deliberately a pure, import-light module: nothing here reaches into
planning, storage or the release layer.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from .evaluators.answer_text import AnswerTextEvaluator
from .evaluators.citation import CitationEvaluator
from .evaluators.claim_support import ClaimSupportEvaluator
from .evaluators.exact_match import ExactMatchEvaluator
from .evaluators.expected_actions import ExpectedActionsEvaluator
from .evaluators.groundedness import GroundednessEvaluator
from .evaluators.latency import LatencyEvaluator
from .evaluators.retrieval import RetrievalEvaluator
from .evaluators.semantic_similarity import SemanticSimilarityEvaluator
from .evaluators.tool_usage import ToolUsageEvaluator
from .evaluator import Evaluator
from .metric_semantics import METRIC_SEMANTICS, registered_metric_names

#: Every evaluator the platform ships, in a stable order.
EVALUATOR_TYPES: tuple[type[Evaluator], ...] = (
    ExactMatchEvaluator,
    LatencyEvaluator,
    ToolUsageEvaluator,
    RetrievalEvaluator,
    CitationEvaluator,
    SemanticSimilarityEvaluator,
    GroundednessEvaluator,
    ClaimSupportEvaluator,
    ExpectedActionsEvaluator,
    AnswerTextEvaluator,
)

#: Exactly the ``metric_name`` values an ``EvaluationResult`` row can carry.
RESOLVABLE_METRIC_NAMES: frozenset[str] = frozenset(
    evaluator_type.metric_name for evaluator_type in EVALUATOR_TYPES
)


def metrics_without_semantics() -> tuple[str, ...]:
    """Evaluator metric names that declare no unit/direction (must be empty).

    ``metric_semantics`` is hand-declared because a unit and a direction are not
    derivable from an evaluator class; this function makes the two vocabularies
    impossible to drift apart in silence. A new evaluator without semantics
    would otherwise be un-thresholdable *and* unnoticed.
    """
    return tuple(sorted(RESOLVABLE_METRIC_NAMES - registered_metric_names()))


def semantics_without_evaluator() -> tuple[str, ...]:
    """Declared metric meanings that no evaluator produces (must be empty)."""
    return tuple(sorted(registered_metric_names() - RESOLVABLE_METRIC_NAMES))


class Measurability(StrEnum):
    """Whether a declared requirement has a measurable evaluation path.

    Four states, deliberately kept apart because they call for different
    actions:

    * ``MEASURED``       — declared at least one metric, every one producible.
      Nothing to do; the completion barrier can enforce it.
    * ``UNMEASURABLE``   — declared metric name(s) no registered evaluator can
      emit. The declaration itself is wrong (or an evaluator was removed), and
      a dataset is forced to claim coverage of something unmeasured. This is a
      configuration defect and is detectable at declaration time.
    * ``UNINSTRUMENTED`` — declared no metric at all, and did not say it needs
      none. Nothing measures this requirement *yet*: it is a known coverage
      hole, not a satisfied requirement.
    * ``NOT_REQUIRED``   — declared no metric *and* explicitly stated that it
      needs no measurement (a gate enforced by policy, for example). This is a
      decision, not a hole, and must stay distinguishable from the above.

    ``UNINSTRUMENTED`` and ``NOT_REQUIRED`` are not inferable from each other:
    only the declaration's owner can say which one is true, which is why the
    requirement carries an explicit ``requires_measurement`` flag.
    """

    MEASURED = "measured"
    UNMEASURABLE = "unmeasurable"
    UNINSTRUMENTED = "uninstrumented"
    NOT_REQUIRED = "not_required"


@dataclass(frozen=True)
class DeclarationMeasurability:
    """The measurability verdict for one requirement's metric declaration."""

    status: Measurability
    #: Names the declaration carries that nothing can produce.
    unresolvable: tuple[str, ...] = ()
    #: Why the status is what it is. ``None`` only for ``MEASURED``.
    reason: str | None = None

    @property
    def measured(self) -> bool:
        return self.status is Measurability.MEASURED


def classify_declaration(
    metrics: Iterable[str],
    *,
    requires_measurement: bool = True,
) -> DeclarationMeasurability:
    """Classify one requirement's ``required_metrics`` declaration.

    Pure and side-effect free: it never rejects a declaration, it only states
    what the declaration means. Interpreters (the planner, an operator, a
    future policy rule) decide what to do with each status.
    """
    declared = tuple(sorted(set(metrics)))
    missing = tuple(sorted(set(declared) - RESOLVABLE_METRIC_NAMES))

    if missing:
        return DeclarationMeasurability(
            status=Measurability.UNMEASURABLE,
            unresolvable=missing,
            reason=(
                "declares metric(s) no registered evaluator produces: "
                + ", ".join(missing)
            ),
        )

    if declared:
        return DeclarationMeasurability(status=Measurability.MEASURED)

    if not requires_measurement:
        return DeclarationMeasurability(
            status=Measurability.NOT_REQUIRED,
            reason="the requirement declares that it needs no metric.",
        )

    return DeclarationMeasurability(
        status=Measurability.UNINSTRUMENTED,
        reason=(
            "no metric is declared and no evaluator measures this requirement; "
            "its evaluation outcome is unobservable."
        ),
    )


def unresolvable(metrics: Iterable[str]) -> tuple[str, ...]:
    """Return the declared metrics no evaluator can produce, sorted."""
    return tuple(
        sorted(set(metrics) - RESOLVABLE_METRIC_NAMES)
    )


def missing_semantics(metrics: Iterable[str]) -> tuple[str, ...]:
    """Names an evaluator *can* produce but the registry does not define.

    Deliberately restricted to :data:`RESOLVABLE_METRIC_NAMES`. A name no
    evaluator produces is a different, already-modelled problem
    (``Measurability.UNMEASURABLE``, see :func:`classify_declaration`) and
    plans are allowed to declare it so that it gets *flagged* rather than
    silently dropped (FR-003/SC-002).

    This answers the narrower question the enforcement points ask — "can this
    metric be produced, yet nobody declared what its number means?" — which must
    never happen: such a metric could be measured, persisted, and then compared
    against a threshold whose unit and direction nobody ever declared.
    """
    return tuple(
        sorted(set(metrics) & RESOLVABLE_METRIC_NAMES - registered_metric_names())
    )


def require_resolvable(metrics: Iterable[str], *, source: str) -> None:
    """Raise when ``metrics`` contains a name nothing can produce.

    Used by callers that build declarations; the argument error surfaces at
    configuration time instead of as an unsatisfiable expectation at the
    completion barrier.
    """
    missing = unresolvable(metrics)
    if missing:
        raise ValueError(
            f"{source} declares metric(s) no evaluator produces: "
            + ", ".join(missing)
            + f". Registered metrics: "
            + ", ".join(sorted(RESOLVABLE_METRIC_NAMES))
            + "."
        )


__all__ = [
    "DeclarationMeasurability",
    "EVALUATOR_TYPES",
    "METRIC_SEMANTICS",
    "Measurability",
    "RESOLVABLE_METRIC_NAMES",
    "classify_declaration",
    "missing_semantics",
    "metrics_without_semantics",
    "require_resolvable",
    "semantics_without_evaluator",
    "unresolvable",
]
