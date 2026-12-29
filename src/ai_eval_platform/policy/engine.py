"""Deterministic release policy evaluation.

This module fills the ``policy`` package that the architecture always reserved
for it (``policy/engine.py`` was an empty file). It is deliberately *not* a
second policy system: it reads and writes the existing ``policies`` /
``policy_versions`` / ``policy_decisions`` tables and produces outcomes from the
values already supported there (``allowed`` / ``blocked`` / ``review``).

Guarantees:

* Pure function of its inputs. The same subject and the same ruleset always
  yield the same ``PolicyEvaluation``; there is no clock, RNG, dictionary
  ordering or I/O in the decision itself.
* No LLM, and no path by which a Memory Gate suggestion influences an outcome.
* Absence of evidence can only ever produce ``blocked``, never ``allowed``.
* An execution that did not complete can only ever produce ``blocked``.
* Evidence that was not validated as valid and complete can only ever produce
  ``blocked``: both validation fields default to ``"unknown"``.
* A completed execution is not sufficient evidence on its own. Under the
  default ruleset every result row must be a successful measurement and every
  dataset case must carry one for every metric the run attempted; the two
  ratios are explicit, configurable rules and their exhaustive defaults can
  only be loosened by a versioned ruleset change.
* A threshold can only be configured for a registered **score** metric: the
  unit, direction and bounds come from ``evaluation.metric_semantics``, so a
  millisecond budget or a tool count is a configuration error instead of a
  comparison that can never fail.
* A metric the operator gated with a threshold, but which nothing measured, can
  only ever produce ``blocked``. A threshold on an unmeasured metric is not a
  pass: it is an unenforced gate.
* Once value gating is enabled (any threshold configured), every
  release-critical score metric must be either thresholded or **explicitly
  waived** in ``ungated_metrics``. Silence blocks: a metric nobody decided
  about is not an acceptable one.
* A statistically established metric regression **blocks**. If a comparison
  persisted for this execution records a release metric as ``regressed`` and
  significant under the alpha *that comparison recorded*, the release is
  refused. The rule introduces no threshold of its own: the p-value is the one
  the statistics layer already applied, and both it and the alpha travel into
  the decision record.
* The default ruleset is resolved once, at import, from
  ``AI_EVAL_POLICY_METRIC_THRESHOLDS`` and ``AI_EVAL_POLICY_VERSION`` (see
  :func:`rules_from_environment`). With neither variable set it is exactly the
  previous, unthresholded gate — same version, same content hash, same
  decisions.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from enum import StrEnum
from math import isfinite
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

from ai_eval_platform.evaluation.failures import MeasurementFailureKind
from ai_eval_platform.evaluation.metric_semantics import (
    semantics_for,
    threshold_bounds_rejection,
    threshold_rejection_reason,
    value_outside_declared_bounds,
)
from ai_eval_platform.policy.statistical_gate import (
    ENV_STATISTICAL_GATE,
    UNGATED_DEFAULT_POLICY_VERSIONS,
    StatisticalGateEvidence,
    StatisticalGateRules,
    parse_statistical_gate,
)
from ai_eval_platform.policy.rule_catalog import (
    CASE_OUTCOME_DECISION_SEMANTICS_VERSION,
    DECISION_SEMANTICS_VERSION,
    RUN_EVIDENCE_DECISION_SEMANTICS_VERSION,
    STATISTICAL_DECISION_SEMANTICS_VERSION,
    PolicyFinding,
    PolicyFindingStatus,
    PolicyOutcome,
    PolicyRuleCategory,
    PolicyRuleId,
    catalog_for_version,
    outcome_precedence,
    serialize_findings,
)




class ExecutionStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


#: Minimum number of distinct evaluated cases a release decision may rest on.
#:
#: This is a release-evidence floor, not a statistical claim. The statistics
#: layer independently refuses comparisons below ``min_observations_per_group``;
#: keeping the two separate means a release cannot borrow statistical validity
#: from a gate that never ran, and it cannot treat a one-case sample as adequate
#: merely because a comparison was not requested.
MIN_RELEASE_CASES = 5

CASE_RISK_LEVELS = ("HIGH", "MEDIUM", "LOW")
CASE_OUTCOME_VALUES = ("PASS", "FAIL", "REVIEW_REQUIRED", "INCONCLUSIVE")
CaseRiskLevel = Literal["HIGH", "MEDIUM", "LOW"]
CaseOutcomeValue = Literal["PASS", "FAIL", "REVIEW_REQUIRED", "INCONCLUSIVE"]
GATEABLE_LLM_JUDGE_METRICS = frozenset({"groundedness"})


class CaseOutcomeRules(BaseModel):
    """Decision semantics 4.0.0 configuration: one explicit resolved-case coverage minimum per risk level."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_resolved_coverage_high: float
    min_resolved_coverage_medium: float
    min_resolved_coverage_low: float

    @field_validator(
        "min_resolved_coverage_high", "min_resolved_coverage_medium", "min_resolved_coverage_low", mode="before"
    )
    @classmethod
    def _fraction(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("a per-risk resolved-case coverage minimum must be a number in [0, 1]")
        return float(value)

    def minimum_for(self, risk: str) -> float:
        return {
            "HIGH": self.min_resolved_coverage_high,
            "MEDIUM": self.min_resolved_coverage_medium,
            "LOW": self.min_resolved_coverage_low,
        }[risk]


class PolicyRules(BaseModel):
    """A versioned, content-hashable ruleset.

    Bump ``policy_version`` for any behavioural change: the version string is
    what a decision records, and the content hash is what makes that record
    verifiable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_name: str = Field(default="release-gate", min_length=1)
    policy_version: str = Field(default="1.7.0", min_length=1)

    require_completed_execution: bool = True
    #: Five distinct cases is the minimum release-evidence sample. It is
    #: deliberately independent of ``statistics.ComparisonConfig``: statistical
    #: validity remains the comparison's responsibility, while this floor
    #: prevents a release from being decided on a token sample at all.
    min_total_cases: int = Field(default=MIN_RELEASE_CASES, ge=1)
    regression_tolerance: float = Field(default=0.0, ge=0.0, le=1.0)
    review_on_candidate_case_failure: bool = True

    #: Minimum share of a metric's result rows that must be successful
    #: measurements. The default is exhaustive: a release decision may rest
    #: only on measurements that were actually taken, so one evaluator error or
    #: unavailable result among otherwise successful rows blocks the release.
    #: Loosening it is an explicit ruleset change that changes the policy
    #: content hash and every subsequent decision; the gate never guesses a
    #: permissive ratio on the operator's behalf.
    min_measurement_success_ratio: float = Field(default=1.0, ge=0.0, le=1.0)

    #: Minimum share of the dataset's cases that must carry a usable
    #: measurement for every metric the evaluation attempted. This is
    #: per-case coverage, not a pass rate: a case with no successful
    #: measurement must not vanish from the evidence. The default is again
    #: exhaustive, and is loosened only by an explicit ruleset change.
    min_case_measurement_coverage: float = Field(default=1.0, ge=0.0, le=1.0)

    # Minimum acceptable *mean* score per metric, for metrics whose value is a
    # score within its declared bounds (``groundedness``, ``semantic_similarity``, ``retrieval``,
    # ``exact_match``, ...). Empty by default: this ruleset's thresholds are an
    # explicit product decision, not something to be guessed here, and an empty
    # map preserves the previous behaviour exactly.
    #
    # Two guarantees attach to every entry:
    #
    # * the mean is computed over rows whose status is ``success`` only, so
    #   ``unavailable`` / ``error`` rows can never be averaged into a passing
    #   score;
    # * a metric named here that nothing measured blocks the release instead of
    #   being skipped — otherwise declaring a threshold would silently weaken
    #   the gate it was meant to tighten.
    #
    # Bump ``policy_version`` whenever the map changes; the version is what a
    # decision records and the content hash is what makes it verifiable.
    metric_thresholds: dict[str, float] = Field(default_factory=dict)

    #: Release-critical score metrics this deployment deliberately does *not*
    #: gate by value, named explicitly. It exists so "no threshold" can be told
    #: apart from "nobody looked": with value gating enabled
    #: (``metric_thresholds`` non-empty), every release-critical score metric
    #: must be either thresholded or waived, and silence blocks the release.
    #:
    #: A waiver is a recorded decision, not a default: it is part of the ruleset,
    #: so it changes the content hash, appears on every decision, and can be
    #: audited. Only registered score metrics can be waived — waiving
    #: ``latency`` would be meaningless, because a score threshold can never
    #: gate it in the first place.
    ungated_metrics: frozenset[str] = frozenset()

    #: Whether a statistically established metric regression blocks a release.
    #:
    #: On by default and fail-closed: a comparison that recorded a metric as
    #: ``regressed`` under its own alpha is evidence that the candidate is worse,
    #: and evidence of harm must not be silently releasable. It can be turned
    #: off only by an explicit ruleset change, which is then visible in the
    #: content hash and on every decision.
    #:
    #: This flag carries no numeric value: it never chooses a p-value cutoff,
    #: an effect size or a tolerance. Those belong to the comparison, which
    #: records the alpha it applied.
    block_on_statistical_regression: bool = True

    statistical_gate: StatisticalGateRules | None = None

    case_outcomes: CaseOutcomeRules | None = None

    run_evidence: Literal["enforced"] | None = None

    @model_validator(mode="after")
    def _sanity(self) -> "PolicyRules":
        if self.case_outcomes is not None:
            if self.statistical_gate is None:
                raise ValueError(
                    "case_outcomes: a decision semantics 4.0.0 ruleset needs a statistical_gate; "
                    "4.0.0 inherits the 3.0.0 gate and has no ungated path."
                )
            judged = sorted(set(self.statistical_gate.gating_metrics) & GATEABLE_LLM_JUDGE_METRICS)
            if judged:
                raise ValueError(
                    "case_outcomes: the statistical gate gates " + ", ".join(judged) + ", produced by an "
                    "llm_judge engine; the inherited gate marks such a metric judge_not_validated, so under "
                    "4.0.0 it could never be measured."
                )

        if self.statistical_gate is not None and self.policy_version in UNGATED_DEFAULT_POLICY_VERSIONS:
            raise ValueError(
                "policy_version: a ruleset with a statistical_gate must not reuse an "
                "ungated default version (" + ", ".join(sorted(UNGATED_DEFAULT_POLICY_VERSIONS)) + ")"
            )

        if self.run_evidence is not None and self.policy_version in UNGATED_DEFAULT_POLICY_VERSIONS:
            raise ValueError(
                "policy_version: a ruleset with run_evidence must not reuse a "
                "default version (" + ", ".join(sorted(UNGATED_DEFAULT_POLICY_VERSIONS)) + ")"
            )

        if self.require_completed_execution is not True:
            # A policy that could allow an incomplete execution is not a gate.
            raise ValueError(
                "require_completed_execution must be True: an execution that "
                "did not complete can never be treated as a successful evaluation."
            )

        for metric_name, threshold in self.metric_thresholds.items():
            if not metric_name or not metric_name.strip():
                raise ValueError(
                    "metric_thresholds keys must be non-empty metric names."
                )

            # A threshold is only enforceable on a registered *score*. The
            # registry carries the unit and direction, so a millisecond budget
            # or a tool count is refused at configuration time instead of being
            # silently compared against a bounded score forever.
            rejection = threshold_rejection_reason(metric_name)

            if rejection is not None:
                raise ValueError(f"metric_thresholds['{metric_name}']: {rejection}")

            bounds_rejection = threshold_bounds_rejection(metric_name, float(threshold))

            if bounds_rejection is not None:
                raise ValueError(
                    f"metric_thresholds['{metric_name}'] must lie within the "
                    f"metric's declared bounds: {bounds_rejection}"
                )

        for metric_name in self.ungated_metrics:
            if not metric_name or not metric_name.strip():
                raise ValueError(
                    "ungated_metrics must contain non-empty metric names."
                )

            rejection = threshold_rejection_reason(metric_name)

            if rejection is not None:
                raise ValueError(f"ungated_metrics: {rejection}")

            if metric_name in self.metric_thresholds:
                raise ValueError(
                    f"metric '{metric_name}' cannot be both gated and waived: "
                    "remove it from ungated_metrics or from metric_thresholds."
                )

        return self

    @field_serializer("ungated_metrics", when_used="json")
    def _serialize_ungated_metrics(self, value: frozenset[str]) -> list[str]:
        return sorted(value)

    @model_serializer(mode="wrap")
    def _omit_absent_statistical_gate(self, handler):
        data = handler(self)
        if self.statistical_gate is None and isinstance(data, dict):
            data.pop("statistical_gate", None)
        if self.case_outcomes is None and isinstance(data, dict):
            data.pop("case_outcomes", None)
        if self.run_evidence is None and isinstance(data, dict):
            data.pop("run_evidence", None)
        return data


ENV_METRIC_THRESHOLDS = "AI_EVAL_POLICY_METRIC_THRESHOLDS"
ENV_POLICY_VERSION = "AI_EVAL_POLICY_VERSION"
ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE = "AI_EVAL_POLICY_REVIEW_ON_CANDIDATE_CASE_FAILURE"
ENV_UNGATED_METRICS = "AI_EVAL_POLICY_UNGATED_METRICS"
ENV_CASE_OUTCOMES = "AI_EVAL_POLICY_CASE_OUTCOMES"
ENV_RUN_EVIDENCE = "AI_EVAL_POLICY_RUN_EVIDENCE"
RUN_EVIDENCE_ENFORCED = "enforced"

#: Version a thresholded ruleset is recorded under when the deployment does not
#: name one. It is deliberately *not* the unthresholded default version: the
#: version is what a decision records, and thresholds change the decision, so
#: the two rulesets must never share a version (``ensure_policy_version`` would
#: refuse that anyway, because their content hashes differ).
#:
#: It is bumped together with ``PolicyRules.policy_version`` but stays a
#: *different* string: 1.6.0 is the unthresholded default, 1.6.1 the thresholded
#: one. Both include the evidence-sufficiency rules, which is why neither may
#: reuse an earlier version.
THRESHOLDED_POLICY_VERSION = "1.7.1"


def parse_metric_thresholds(spec: str) -> dict[str, float]:
    """Parse ``"groundedness=0.7,semantic_similarity=0.8"`` into a threshold map.

    Deliberately strict: a malformed entry raises instead of being skipped. A
    silently dropped threshold would remove a gate the operator believed was
    active, which is the failure mode this whole rule exists to prevent.
    """
    thresholds: dict[str, float] = {}

    for raw in spec.split(","):
        entry = raw.strip()

        if not entry:
            continue

        name, separator, value = entry.partition("=")
        metric_name = name.strip()

        if not separator or not metric_name:
            raise ValueError(
                f"{ENV_METRIC_THRESHOLDS} entry {entry!r} is not of the form "
                "'<metric>=<score>'."
            )

        try:
            score = float(value.strip())
        except ValueError:
            raise ValueError(
                f"{ENV_METRIC_THRESHOLDS} entry {entry!r} does not carry a "
                "numeric score."
            ) from None

        if metric_name in thresholds:
            raise ValueError(
                f"{ENV_METRIC_THRESHOLDS} names metric '{metric_name}' more than "
                "once."
            )

        rejection = threshold_rejection_reason(metric_name)

        if rejection is not None:
            raise ValueError(f"{ENV_METRIC_THRESHOLDS} entry {entry!r}: {rejection}")

        bounds_rejection = threshold_bounds_rejection(metric_name, score)

        if bounds_rejection is not None:
            raise ValueError(
                f"{ENV_METRIC_THRESHOLDS} entry {entry!r} must lie within the "
                f"metric's declared bounds: {bounds_rejection}"
            )

        thresholds[metric_name] = score

    return thresholds


def parse_review_on_candidate_case_failure(raw: str | None) -> bool | None:
    if raw is None or not raw.strip():
        return None
    value = raw.strip()
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError(f"{ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE} must be exactly 'true' or 'false'.")


def parse_ungated_metrics(raw: str | None) -> frozenset[str] | None:
    if raw is None or not raw.strip():
        return None
    names: list[str] = []
    for position, entry in enumerate(raw.split(","), start=1):
        name = entry.strip()
        if not name:
            raise ValueError(f"{ENV_UNGATED_METRICS} entry {position} is empty.")
        if name in names:
            raise ValueError(f"{ENV_UNGATED_METRICS} entry {position} repeats an earlier metric.")
        if threshold_rejection_reason(name) is not None:
            raise ValueError(f"{ENV_UNGATED_METRICS} entry {position} is not a registered score metric.")
        names.append(name)
    return frozenset(names)


def _validation_locations(exc: ValidationError) -> str:
    problems = set()
    for error in exc.errors(include_input=False, include_context=False, include_url=False):
        kind = str(error.get("type", "invalid"))
        location = "unknown_key" if kind == "extra_forbidden" else "/".join(str(part) for part in error.get("loc", ()))
        problems.add(location + ":" + kind)
    return "; ".join(sorted(problems))


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(token)


def parse_case_outcomes(raw: str | None) -> CaseOutcomeRules | None:
    if raw is None or not raw.strip():
        return None
    try:
        payload = json.loads(raw, parse_constant=_reject_non_finite_constant)
    except ValueError:
        raise ValueError(f"{ENV_CASE_OUTCOMES} is not valid JSON") from None
    if not isinstance(payload, dict):
        raise ValueError(f"{ENV_CASE_OUTCOMES} must be a JSON object")
    try:
        return CaseOutcomeRules.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"{ENV_CASE_OUTCOMES} is not a valid case outcome policy ({_validation_locations(exc)})") from None


def parse_run_evidence(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    if raw.strip() != RUN_EVIDENCE_ENFORCED:
        raise ValueError(f"{ENV_RUN_EVIDENCE} accepts only '{RUN_EVIDENCE_ENFORCED}'")
    return RUN_EVIDENCE_ENFORCED


def _policy_rules_from_variables(variables: tuple[str, ...], **fields: Any) -> PolicyRules:
    try:
        return PolicyRules(**fields)
    except ValidationError as exc:
        problems = sorted(
            "/".join(str(part) for part in error.get("loc", ())) + ":" + str(error.get("type", "invalid"))
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        )
        raise ValueError(
            f"{', '.join(variables)} do not form a valid policy ({'; '.join(problems)})"
        ) from None


def metric_thresholds_from_environment(
    environ: Mapping[str, str] | None = None,
) -> dict[str, float]:
    """The configured thresholds, from ``environ`` or the process environment."""
    source = os.environ if environ is None else environ
    return parse_metric_thresholds(source.get(ENV_METRIC_THRESHOLDS, ""))


def rules_from_environment(
    environ: Mapping[str, str] | None = None,
) -> PolicyRules:
    """Build a ruleset from the deployment's environment.

    No variable set yields :class:`PolicyRules` unchanged, so a deployment that
    configures nothing keeps the previous behaviour and the previous version.

    Setting ``AI_EVAL_POLICY_METRIC_THRESHOLDS`` opts into the metric gate and
    moves the ruleset to ``AI_EVAL_POLICY_VERSION`` (default
    :data:`THRESHOLDED_POLICY_VERSION`). Changing the thresholds later requires
    bumping that version: the persisted ``policy_versions`` row for a version is
    content-hashed and re-verified, so a silent config drift is refused rather
    than recorded as the same policy.
    """
    source = os.environ if environ is None else environ
    thresholds = parse_metric_thresholds(source.get(ENV_METRIC_THRESHOLDS, ""))
    gate = parse_statistical_gate(source.get(ENV_STATISTICAL_GATE))
    explicit_version = (source.get(ENV_POLICY_VERSION) or "").strip()
    review = parse_review_on_candidate_case_failure(source.get(ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE))
    ungated = parse_ungated_metrics(source.get(ENV_UNGATED_METRICS))
    case_outcomes = parse_case_outcomes(source.get(ENV_CASE_OUTCOMES))
    run_evidence = parse_run_evidence(source.get(ENV_RUN_EVIDENCE))

    if run_evidence is not None:
        if case_outcomes is not None and gate is None:
            raise ValueError(f"{ENV_CASE_OUTCOMES} is set, so {ENV_STATISTICAL_GATE} must be set.")
        if not explicit_version or explicit_version in UNGATED_DEFAULT_POLICY_VERSIONS:
            raise ValueError(
                f"{ENV_RUN_EVIDENCE} is set, so {ENV_POLICY_VERSION} must name the policy version explicitly "
                "and must not reuse a default version (" + ", ".join(sorted(UNGATED_DEFAULT_POLICY_VERSIONS)) + ")."
            )
        configured = {
            ENV_METRIC_THRESHOLDS: ("metric_thresholds", thresholds or None),
            ENV_STATISTICAL_GATE: ("statistical_gate", gate),
            ENV_CASE_OUTCOMES: ("case_outcomes", case_outcomes),
            ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE: ("review_on_candidate_case_failure", review),
            ENV_UNGATED_METRICS: ("ungated_metrics", ungated),
            ENV_RUN_EVIDENCE: ("run_evidence", run_evidence),
            ENV_POLICY_VERSION: ("policy_version", explicit_version),
        }
        present = {name: item for name, item in configured.items() if item[1] is not None}
        return _policy_rules_from_variables(tuple(present), **dict(present.values()))

    if case_outcomes is not None:
        if gate is None:
            raise ValueError(
                f"{ENV_CASE_OUTCOMES} is set, so {ENV_STATISTICAL_GATE} must be set: "
                "decision semantics 4.0.0 inherits the statistical gate and has no ungated path."
            )
        if not explicit_version:
            raise ValueError(
                f"{ENV_CASE_OUTCOMES} is set, so {ENV_POLICY_VERSION} must name "
                "the policy version explicitly."
            )
        if explicit_version in UNGATED_DEFAULT_POLICY_VERSIONS:
            raise ValueError(
                f"{ENV_CASE_OUTCOMES} is set, so {ENV_POLICY_VERSION} must not reuse a "
                "default policy version (" + ", ".join(sorted(UNGATED_DEFAULT_POLICY_VERSIONS)) + ")."
            )
        fields_4: dict[str, Any] = {
            "metric_thresholds": thresholds,
            "policy_version": explicit_version,
            "statistical_gate": gate,
            "case_outcomes": case_outcomes,
        }
        if review is not None:
            fields_4["review_on_candidate_case_failure"] = review
        if ungated is not None:
            fields_4["ungated_metrics"] = ungated
        names_4 = (
            (ENV_CASE_OUTCOMES, ENV_STATISTICAL_GATE)
            + ((ENV_METRIC_THRESHOLDS,) if thresholds else ())
            + ((ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE,) if review is not None else ())
            + ((ENV_UNGATED_METRICS,) if ungated is not None else ())
            + (ENV_POLICY_VERSION,)
        )
        return _policy_rules_from_variables(names_4, **fields_4)

    if review is not None or ungated is not None:
        variables = tuple(
            name
            for name, value in ((ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE, review), (ENV_UNGATED_METRICS, ungated))
            if value is not None
        )
        if not explicit_version:
            raise ValueError(
                f"{' and '.join(variables)} is set, so {ENV_POLICY_VERSION} must name "
                "the policy version explicitly."
            )
        if explicit_version in UNGATED_DEFAULT_POLICY_VERSIONS:
            raise ValueError(
                f"{' and '.join(variables)} is set, so {ENV_POLICY_VERSION} must not reuse a "
                "default policy version (" + ", ".join(sorted(UNGATED_DEFAULT_POLICY_VERSIONS)) + ")."
            )
        fields: dict[str, Any] = {
            "metric_thresholds": thresholds,
            "policy_version": explicit_version,
            "statistical_gate": gate,
        }
        if review is not None:
            fields["review_on_candidate_case_failure"] = review
        if ungated is not None:
            fields["ungated_metrics"] = ungated
        names = variables + ((ENV_METRIC_THRESHOLDS,) if thresholds else ()) + ((ENV_STATISTICAL_GATE,) if gate is not None else ()) + (ENV_POLICY_VERSION,)
        return _policy_rules_from_variables(names, **fields)

    if not thresholds and gate is None:
        if explicit_version:
            # A version alone is not a policy change; accepting it would only
            # relabel an unchanged ruleset.
            raise ValueError(
                f"{ENV_POLICY_VERSION} is set but {ENV_METRIC_THRESHOLDS} is "
                "empty, so there is nothing to version."
            )
        return PolicyRules()

    if gate is not None:
        if not explicit_version:
            raise ValueError(
                f"{ENV_STATISTICAL_GATE} is set, so {ENV_POLICY_VERSION} must name "
                "the gated policy version explicitly."
            )
        return PolicyRules(
            metric_thresholds=thresholds,
            policy_version=explicit_version,
            statistical_gate=gate,
        )

    version = explicit_version or THRESHOLDED_POLICY_VERSION

    return PolicyRules(metric_thresholds=thresholds, policy_version=version)


#: The ruleset a deployment runs when it does not construct one.
#:
#: Resolved once, at import, so that every default path agrees: ``planning``
#: derives ``DEFAULT_POLICY_VERSION`` from this object, and a plan pinned to a
#: version other than the service's own is refused before execution. Reading the
#: environment per construction site instead would let those two disagree.
#:
#: With ``AI_EVAL_POLICY_METRIC_THRESHOLDS`` set, this is a thresholded ruleset
#: under its own version; otherwise it is the *1.2.0* gate — the same outcomes
#: as before, versioned because the ruleset gained ``ungated_metrics`` (its
#: content hash changed, and a persisted version must never change hash).
DEFAULT_RULES = rules_from_environment()


FAILURE_KIND_COUNT_KEYS = frozenset(
    {kind.value for kind in MeasurementFailureKind} | {"missing", "unknown"}
)


class MetricMeasurement(BaseModel):
    """What one metric actually measured for one version.

    ``measured_rows`` counts the result rows that recorded a ``success`` status
    *and* a numeric value; ``total_rows`` counts every row for that metric. The
    two are different facts on purpose — a metric can have a hundred rows and
    zero measurements, and a threshold would then be comparing against nothing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str = Field(min_length=1)
    measured_rows: int = Field(default=0, ge=0)
    total_rows: int = Field(default=0, ge=0)
    mean_score: float | None = None

    #: Rows whose status is ``success``, whether or not they carry a numeric
    #: score. A retrieval row measured without expected sources records a count
    #: and no score; it is still a successful measurement, while a threshold on
    #: it remains unenforceable. When a caller does not report this count, the
    #: numeric ``measured_rows`` is used, preserving the previous contract.
    successful_rows: int | None = Field(default=None, ge=0)

    out_of_range_rows: int = Field(default=0, ge=0)

    failure_kind_counts: dict[str, int] = Field(default_factory=dict)

    @field_validator("failure_kind_counts")
    @classmethod
    def _known_failure_kinds(cls, value: dict[str, int]) -> dict[str, int]:
        for key, count in value.items():
            if key not in FAILURE_KIND_COUNT_KEYS:
                raise ValueError(
                    f"failure_kind_counts key '{key}' is not a measurement "
                    "failure kind, 'missing' or 'unknown'"
                )
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise ValueError(
                    f"failure_kind_counts['{key}'] must be a positive integer"
                )
        return {key: value[key] for key in sorted(value)}

    @field_serializer("failure_kind_counts")
    def _serialize_failure_kind_counts(self, value: dict[str, int]) -> dict[str, int]:
        return {key: value[key] for key in sorted(value)}

    @model_validator(mode="after")
    def counts_must_fit_total(self) -> "MetricMeasurement":
        if self.measured_rows > self.total_rows:
            raise ValueError("measured_rows cannot exceed total_rows")
        if self.successful_row_count > self.total_rows:
            raise ValueError("successful_rows cannot exceed total_rows")
        if self.successful_row_count + self.out_of_range_rows > self.total_rows:
            raise ValueError(
                "successful rows plus out_of_range_rows cannot exceed total_rows"
            )
        if self.mean_score is not None and not isfinite(self.mean_score):
            raise ValueError("mean_score must be finite")
        return self

    @property
    def out_of_range(self) -> bool:
        return self.out_of_range_rows > 0 or (
            self.mean_score is not None
            and value_outside_declared_bounds(self.metric_name, self.mean_score)
        )

    @property
    def successful_row_count(self) -> int:
        if self.successful_rows is None:
            return self.measured_rows
        return self.successful_rows

    @property
    def measured(self) -> bool:
        return self.measured_rows > 0 and self.mean_score is not None


class CaseMeasurementCoverage(BaseModel):
    """How many of the expected cases carry usable measurements.

    ``measured_cases`` counts cases whose every attempted metric has a
    ``success`` result row with a comparable number. ``missing_case_ids`` names
    the cases that do not, so an operator can see which evidence is absent
    instead of reading only an aggregate ratio.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_cases: int = Field(ge=0)
    measured_cases: int = Field(ge=0)
    missing_case_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def measured_within_expected(self) -> "CaseMeasurementCoverage":
        if self.measured_cases > self.expected_cases:
            raise ValueError(
                "measured_cases cannot exceed expected_cases"
            )
        return self

    @property
    def coverage(self) -> float | None:
        if self.expected_cases <= 0:
            return None
        return self.measured_cases / self.expected_cases


class DatasetCaseCoverage(BaseModel):
    """Declared dataset population versus the cases that were actually measured.

    This is deliberately separate from :class:`CaseMeasurementCoverage`.
    ``declared_cases`` is the dataset version's own declaration; ``selected``
    is how many case rows exist in that version, ``executed`` is how many have
    any result row, and ``measured`` is how many have a usable result for every
    metric the run attempted. A short dataset cannot silently become complete
    coverage of itself.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: str = Field(min_length=1)
    declared_cases: int | None = Field(default=None, ge=0)
    selected_cases: int = Field(default=0, ge=0)
    executed_cases: int = Field(default=0, ge=0)
    measured_cases: int = Field(default=0, ge=0)
    missing_case_ids: tuple[str, ...] = ()
    duplicate_case_ids: tuple[str, ...] = ()

    @property
    def coverage(self) -> float | None:
        if self.declared_cases is None or self.declared_cases <= 0:
            return None
        return self.measured_cases / self.declared_cases

    @property
    def declared_population_is_complete(self) -> bool:
        return (
            self.declared_cases is not None
            and self.selected_cases == self.declared_cases
        )


class MetricRegression(BaseModel):
    """One persisted, statistically established metric regression.

    Deliberately self-describing: the record carries the alpha the comparison
    used, so the policy never has to invent one. Construction refuses a record
    that is not significant under its own alpha — a "regression" label alone is
    not evidence, and this model is the boundary where that is enforced.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    metric_name: str = Field(min_length=1)
    differential_analysis_id: str = Field(min_length=1)
    #: Holm-adjusted p-value from the persisted comparison.
    adjusted_p_value: float = Field(ge=0.0, le=1.0)
    #: The alpha the comparison applied when it called this significant.
    alpha: float = Field(gt=0.0, lt=1.0)
    median_difference: float | None = None
    rank_biserial_correlation: float | None = Field(default=None, ge=-1.0, le=1.0)
    baseline_median: float | None = None
    candidate_median: float | None = None

    @model_validator(mode="after")
    def validate_significance(self) -> "MetricRegression":
        if not self.adjusted_p_value < self.alpha:
            raise ValueError(
                "a MetricRegression must be significant under its own recorded "
                f"alpha: adjusted_p_value {self.adjusted_p_value} is not below "
                f"alpha {self.alpha}"
            )
        return self


class CaseOutcomeRecord(BaseModel):
    """One classified candidate case's derived outcome, read only under decision semantics 4.0.0."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    risk: CaseRiskLevel
    outcome: CaseOutcomeValue
    reason_codes: tuple[str, ...] = ()


class DatasetClassificationCounts(BaseModel):
    """Declared classified cases per risk level, and unclassified cases, of one candidate dataset version."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: str = Field(min_length=1)
    declared_high: int = Field(ge=0, strict=True)
    declared_medium: int = Field(ge=0, strict=True)
    declared_low: int = Field(ge=0, strict=True)
    unclassified_cases: int = Field(ge=0, strict=True)

    def declared(self, risk: str) -> int:
        return {"HIGH": self.declared_high, "MEDIUM": self.declared_medium, "LOW": self.declared_low}[risk]

    @property
    def classified_cases(self) -> int:
        return self.declared_high + self.declared_medium + self.declared_low


class AffectedRun(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["candidate", "baseline"]
    agent_version_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    dataset_version_id: str | None = None
    case_id: str | None = None
    external_case_id: str | None = None
    run_id: str = Field(min_length=1)
    completeness: Literal["INCOMPLETE", "CONTRADICTORY", "UNKNOWN"]
    causes: tuple[str, ...] = ()


class RunEvidenceVersion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["candidate", "baseline"]
    agent_version_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    total_runs: int = Field(ge=0, strict=True)
    incomplete_runs: int = Field(ge=0, strict=True)
    unknown_runs: int = Field(ge=0, strict=True)
    measured_passes: int = Field(ge=0, strict=True)
    counted_passes: int = Field(ge=0, strict=True)


class RemovedCheck(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str = Field(min_length=1)
    metrics: tuple[str, ...] = ()


PROFILE_CHECK_CAPABILITIES = ("tools", "retrieval")


class ProfileEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unknown_capabilities: tuple[Literal["tools", "retrieval"], ...] = ()
    removed_checks: tuple[RemovedCheck, ...] = ()


class RunEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    versions: tuple[RunEvidenceVersion, ...] = ()
    affected: tuple[AffectedRun, ...] = ()
    profiles: ProfileEvidence | None = None

    @model_validator(mode="after")
    def _counts_match_the_named_runs(self) -> "RunEvidence":
        roles = [item.role for item in self.versions]
        if len(set(roles)) != len(roles) or {item.role for item in self.affected} - set(roles):
            raise ValueError("run evidence must describe each version once and every affected run's version")
        for item in self.versions:
            own = [run.completeness for run in self.affected if run.role == item.role]
            if (own.count("UNKNOWN"), len(own) - own.count("UNKNOWN")) != (item.unknown_runs, item.incomplete_runs):
                raise ValueError("run evidence counts do not match the affected runs")
            if len(own) > item.total_runs or item.counted_passes > item.measured_passes:
                raise ValueError("run evidence counts exceed the runs they describe")
        return self


NAMED_RUNS_LIMIT = 10


def describe_affected_runs(runs: tuple[AffectedRun, ...]) -> str:
    named = [
        f"{run.external_case_id or run.case_id or run.run_id} ({run.role} {run.version}, {run.completeness}"
        + (f": {', '.join(run.causes)}" if run.causes else "")
        + ")"
        for run in runs[:NAMED_RUNS_LIMIT]
    ]
    rest = len(runs) - len(named)
    return "; ".join(named) + (f"; and {rest} more" if rest else "")


class PolicySubject(BaseModel):
    """The validated facts a decision is made from.

    Every field is derived from persisted state. Nothing here is supplied by an
    LLM or by the caller's assertion.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_status: ExecutionStatus
    candidate_version_id: str = Field(min_length=1)
    baseline_version_id: str | None = None

    total_cases: int = Field(ge=0)
    passed_cases: int = Field(ge=0)
    failed_cases: int = Field(ge=0)

    candidate_evidence_count: int = Field(ge=0)
    baseline_evidence_count: int = Field(ge=0)
    evidence_version_mismatches: tuple[str, ...] = ()

    # Validation outcome produced by the evidence validator before the decision.
    # Both default to "unknown" so a caller that does not prove validation can
    # never obtain ``allowed``.
    evidence_validation_status: str = Field(default="unknown", min_length=1)
    evidence_completeness_status: str = Field(default="unknown", min_length=1)

    # Candidate-side per-metric aggregates. Defaults to empty so a caller that
    # has not been taught to report them still produces a valid subject — and,
    # because a threshold on a metric that is absent blocks, that caller cannot
    # accidentally obtain ``allowed`` for a gated metric.
    metric_measurements: tuple[MetricMeasurement, ...] = ()

    #: Per-case coverage derived from the same persisted result rows. ``None``
    #: means the caller did not report coverage, not that every case was
    #: measured; the release service always reports it for dataset-backed
    #: evaluations.
    case_measurement_coverage: CaseMeasurementCoverage | None = None

    #: Baseline-side measurements. ``None`` means the caller did not report
    #: them, preserving the previous contract for direct policy callers; the
    #: release service always reports a tuple (possibly empty) when a baseline
    #: is declared, so an empty baseline cannot be mistaken for adequate
    #: evidence.
    baseline_metric_measurements: tuple[MetricMeasurement, ...] | None = None
    baseline_case_measurement_coverage: CaseMeasurementCoverage | None = None

    #: Declared-versus-measured dataset coverage. Empty means the caller did
    #: not report it; the release service always reports one entry per
    #: candidate dataset version, including an explicit unknown entry.
    dataset_case_coverage: tuple[DatasetCaseCoverage, ...] = ()

    #: Score metrics this execution's plan declared as release-required (the
    #: deduplicated ``required_metric_names`` of its expected matrix). Used by
    #: the missing-threshold rule: with value gating enabled, a release-critical
    #: score metric that is neither thresholded nor waived blocks the release.
    #: Defaults to empty so a caller that has not been taught to declare them
    #: keeps the previous behaviour exactly.
    release_critical_metrics: tuple[str, ...] = ()

    #: Regressions read from comparisons persisted for this execution. Each
    #: record carries the comparison's own adjusted p-value and alpha, so this
    #: subject asserts nothing the statistics layer did not establish. Empty
    #: means "no persisted comparison reported a regression", not "no regression
    #: exists".
    comparison_regressions: tuple[MetricRegression, ...] = ()

    statistical_gate: StatisticalGateEvidence | None = None

    case_outcomes: tuple[CaseOutcomeRecord, ...] = ()
    dataset_classification: tuple[DatasetClassificationCounts, ...] = ()

    run_evidence: RunEvidence | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_statistical_gate(self, handler):
        data = handler(self)
        if self.statistical_gate is None and isinstance(data, dict):
            data.pop("statistical_gate", None)
        if isinstance(data, dict):
            if not self.case_outcomes:
                data.pop("case_outcomes", None)
            if not self.dataset_classification:
                data.pop("dataset_classification", None)
            if self.run_evidence is None:
                data.pop("run_evidence", None)
        return data

    @model_validator(mode="after")
    def _case_evidence_is_consistent(self) -> "PolicySubject":
        dataset_ids = [item.dataset_version_id for item in self.dataset_classification]
        if dataset_ids != sorted(set(dataset_ids)):
            raise ValueError("dataset_classification must name each dataset version once, sorted by id")
        keys = [(item.dataset_version_id, item.case_id) for item in self.case_outcomes]
        if keys != sorted(set(keys)):
            raise ValueError("case_outcomes must name each case once, sorted by dataset version and case id")
        by_dataset = {item.dataset_version_id: item for item in self.dataset_classification}
        tally: dict[tuple[str, str], int] = {}
        for item in self.case_outcomes:
            if item.dataset_version_id not in by_dataset:
                raise ValueError(
                    f"case_outcomes names dataset version '{item.dataset_version_id}', which has no classification counts"
                )
            key = (item.dataset_version_id, item.risk)
            tally[key] = tally.get(key, 0) + 1
            if tally[key] > by_dataset[item.dataset_version_id].declared(item.risk):
                raise ValueError(
                    f"case_outcomes holds more {item.risk} cases for dataset version "
                    f"'{item.dataset_version_id}' than it declares"
                )
        return self

    @model_validator(mode="after")
    def _counts_are_consistent(self) -> "PolicySubject":
        if self.passed_cases + self.failed_cases > self.total_cases:
            raise ValueError(
                "passed_cases + failed_cases cannot exceed total_cases"
            )
        return self

    @model_validator(mode="after")
    def _order_regressions(self) -> "PolicySubject":
        names = [item.metric_name for item in self.comparison_regressions]
        if len(set(names)) != len(names):
            raise ValueError(
                "comparison_regressions must name each metric at most once"
            )
        if names != sorted(names):
            raise ValueError(
                "comparison_regressions must be sorted by metric name: the "
                "decision must be reproducible from the same evidence"
            )
        return self

    @property
    def baseline_declared(self) -> bool:
        return self.baseline_version_id is not None

    @property
    def candidate_pass_rate(self) -> float | None:
        if self.total_cases <= 0:
            return None
        return self.passed_cases / self.total_cases

    @property
    def baseline_pass_rate(self) -> float | None:
        """Baseline pass rate, when the caller supplied one.

        Baselines are evaluated as their own subject; this property is only
        meaningful when ``passed_cases``/``total_cases`` describe the baseline.
        """
        if self.total_cases <= 0:
            return None
        return self.passed_cases / self.total_cases


class PolicyEvaluation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: PolicyOutcome
    rule_id: PolicyRuleId = Field(min_length=1)
    category: PolicyRuleCategory = PolicyRuleCategory.ACCEPTANCE
    reasons: tuple[str, ...] = Field(min_length=1)
    missing_requirements: tuple[str, ...] = ()
    metrics: dict[str, Any] = Field(default_factory=dict)
    findings: tuple[PolicyFinding, ...] = ()
    decision_semantics_version: str = DECISION_SEMANTICS_VERSION


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def rules_content_hash(rules: PolicyRules) -> str:
    return hashlib.sha256(canonical_json(rules.model_dump(mode="json")).encode("utf-8")).hexdigest()


def decision_semantics_version_for(rules: PolicyRules) -> str:
    if rules.run_evidence is not None:
        return RUN_EVIDENCE_DECISION_SEMANTICS_VERSION
    if rules.case_outcomes is not None:
        return CASE_OUTCOME_DECISION_SEMANTICS_VERSION
    if rules.statistical_gate is None:
        return DECISION_SEMANTICS_VERSION
    return STATISTICAL_DECISION_SEMANTICS_VERSION


GATE_EVIDENCE_MISMATCH = "statistical gate evidence does not match the pinned rules"


def _verified_gate_evidence(gate: StatisticalGateRules, evidence: StatisticalGateEvidence) -> None:
    problems: list[str] = []
    if evidence.method_version != gate.method_version:
        problems.append("method_version")
    if abs(evidence.alpha - gate.alpha) > 1e-12:
        problems.append("alpha")
    names = {metric.metric_name for metric in evidence.metrics}
    if names != set(gate.gating_metrics):
        problems.append("gating_metrics")
    if not set(evidence.metrics_without_evaluator) <= set(gate.gating_metrics):
        problems.append("metrics_without_evaluator")
    for metric in evidence.metrics:
        name = metric.metric_name
        if name not in gate.margins:
            continue
        if abs(metric.margin - gate.margins[name]) > 1e-12:
            problems.append(f"margin:{name}")
        semantics = semantics_for(name)
        if semantics is None or metric.scale != semantics.scale:
            problems.append(f"scale:{name}")
        if metric.status == "UNMEASURABLE":
            continue
        if metric.status == "MEANINGFUL_REGRESSION" and not metric.p_margin_regression_adjusted < gate.alpha:
            problems.append(f"status:{name}")
        if metric.status == "NON_INFERIOR" and metric.p_margin_regression_adjusted < gate.alpha:
            problems.append(f"status:{name}")
        if metric.regression_detected != (metric.p_zero_regression_adjusted < gate.alpha):
            problems.append(f"regression_detected:{name}")
    if problems:
        raise ValueError(f"{GATE_EVIDENCE_MISMATCH}: {', '.join(problems)}")


def _undecided_release_critical_metrics(gate: StatisticalGateRules, release_critical: set[str]) -> list[str]:
    decided = set(gate.gating_metrics) | set(gate.statistically_ungated_metrics)
    undecided = []
    for name in sorted(release_critical - decided):
        semantics = semantics_for(name)
        if semantics is not None and semantics.is_score:
            undecided.append(name)
    return undecided


RUN_EVIDENCE_OUTCOME_ORDER = (
    PolicyOutcome.BLOCKED,
    PolicyOutcome.INCONCLUSIVE,
    PolicyOutcome.REVIEW,
    PolicyOutcome.ALLOWED,
)


def evaluate_release_policy(
    subject: PolicySubject,
    candidate_pass_rate: float | None,
    baseline_pass_rate: float | None,
    *,
    rules: PolicyRules = DEFAULT_RULES,
    rule_evaluation_order: tuple[PolicyRuleId, ...] | None = None,
) -> PolicyEvaluation:
    semantics_version = decision_semantics_version_for(rules)
    case_semantics = rules.case_outcomes is not None
    gated = rules.statistical_gate is not None
    run_semantics = rules.run_evidence is not None
    if not run_semantics and subject.run_evidence is not None:
        raise ValueError("run evidence was supplied but the pinned rules configure no run_evidence")
    if not case_semantics and (subject.case_outcomes or subject.dataset_classification):
        raise ValueError(
            "case outcome evidence was supplied but the pinned rules configure no case_outcomes"
        )
    if not gated and subject.statistical_gate is not None:
        raise ValueError(
            "statistical_gate evidence was supplied but the pinned rules configure no statistical_gate"
        )
    if gated and subject.statistical_gate is not None:
        _verified_gate_evidence(rules.statistical_gate, subject.statistical_gate)
    entries = catalog_for_version(semantics_version)
    entry_by_id = {entry.rule_id: entry for entry in entries}

    def _finding(rule_id, status, reason_codes=(), reasons=(), missing=(), metrics=None, observed=None, expected=None):
        entry = entry_by_id[rule_id]
        return PolicyFinding(
            rule_id=rule_id,
            category=entry.category,
            outcome=entry.outcome,
            status=status,
            reason_codes=tuple(reason_codes),
            reasons=tuple(reasons),
            missing_requirements=tuple(missing),
            metrics=dict(metrics or {}),
            observed=dict(observed or {}),
            expected=dict(expected or {}),
        )

    def _matched(rule_id, reasons, missing=(), metrics=None, observed=None, expected=None, reason_codes=()):
        return _finding(rule_id, PolicyFindingStatus.MATCHED, reason_codes, reasons, missing, metrics, observed, expected)

    def _not_matched(rule_id, observed=None, expected=None, metrics=None):
        return _finding(rule_id, PolicyFindingStatus.NOT_MATCHED, (), (), (), metrics, observed, expected)

    def _not_evaluated(rule_id, code, observed=None, expected=None):
        return _finding(rule_id, PolicyFindingStatus.NOT_EVALUATED, (code,), (), (), {}, observed, expected)

    OUT_OF_RANGE_PRECONDITION = "precondition_unmet:out_of_range_measurement"

    def _bounded_out_of_range(measurements):
        result: dict[str, MetricMeasurement] = {}
        for measurement in measurements or ():
            semantics = semantics_for(measurement.metric_name)
            if semantics is None or not semantics.has_declared_bounds:
                continue
            if measurement.out_of_range:
                result[measurement.metric_name] = measurement
        return result

    candidate_out_of_range = _bounded_out_of_range(subject.metric_measurements)
    baseline_out_of_range = _bounded_out_of_range(subject.baseline_metric_measurements)

    def _median_out_of_range(regression):
        return any(
            median is not None and value_outside_declared_bounds(regression.metric_name, median)
            for median in (regression.baseline_median, regression.candidate_median)
        )

    untrusted_regressions = sorted(
        regression.metric_name
        for regression in subject.comparison_regressions
        if regression.metric_name in candidate_out_of_range
        or regression.metric_name in baseline_out_of_range
        or _median_out_of_range(regression)
    )
    out_of_range_metrics = sorted(
        set(candidate_out_of_range) | set(baseline_out_of_range) | set(untrusted_regressions)
    )

    observed_thresholds: dict[str, dict[str, Any]] = {}
    untrusted_threshold_metrics: list[str] = []
    undefined: list[str] = []
    missing_thresholds: list[str] = []
    unmeasured_threshold_metrics: list[str] = []
    below_threshold_metrics: list[str] = []
    if rules.metric_thresholds:
        undefined = sorted(
            name for name in subject.release_critical_metrics if semantics_for(name) is None
        )
        ungated = set(rules.ungated_metrics)
        missing_thresholds = sorted(
            name
            for name in subject.release_critical_metrics
            if (semantics := semantics_for(name)) is not None
            and semantics.is_score
            and name not in rules.metric_thresholds
            and name not in ungated
        )
        by_name = {m.metric_name: m for m in subject.metric_measurements}
        for metric_name in sorted(rules.metric_thresholds):
            threshold = float(rules.metric_thresholds[metric_name])
            measurement = by_name.get(metric_name)
            mean_score = measurement.mean_score if measurement is not None and measurement.measured else None
            semantics = semantics_for(metric_name)
            direction = semantics.direction if semantics is not None else "higher_is_better"
            observed_thresholds[metric_name] = {
                "threshold": threshold,
                "mean_score": mean_score,
                "measured_rows": measurement.measured_rows if measurement is not None else 0,
                "total_rows": measurement.total_rows if measurement is not None else 0,
                "direction": direction,
                "unit": semantics.unit if semantics is not None else "unknown",
            }
            if mean_score is None:
                unmeasured_threshold_metrics.append(metric_name)
                continue
            if metric_name in candidate_out_of_range:
                untrusted_threshold_metrics.append(metric_name)
                continue
            if direction == "lower_is_better":
                if mean_score > threshold:
                    below_threshold_metrics.append(metric_name)
            elif mean_score < threshold:
                below_threshold_metrics.append(metric_name)

    def _check_execution_not_completed():
        if subject.execution_status is not ExecutionStatus.COMPLETED:
            return _matched(
                PolicyRuleId.EXECUTION_NOT_COMPLETED,
                (f"Execution status is '{subject.execution_status.value}'; a release decision requires a completed execution.",),
                ("execution.completed",),
                {"execution_status": subject.execution_status.value},
                {},
                {},
            )
        return _not_matched(PolicyRuleId.EXECUTION_NOT_COMPLETED)

    def _check_no_evaluation_results():
        if subject.total_cases == 0:
            return _matched(
                PolicyRuleId.NO_EVALUATION_RESULTS,
                (f"Only {subject.total_cases} evaluated case(s); policy requires at least {rules.min_total_cases}.",),
                ("evidence.evaluated_cases",),
                {"total_cases": subject.total_cases},
                {"total_cases": subject.total_cases},
                {"min_total_cases": rules.min_total_cases},
            )
        return _not_matched(PolicyRuleId.NO_EVALUATION_RESULTS, {"total_cases": subject.total_cases}, {"min_total_cases": rules.min_total_cases})

    def _check_evaluation_sample_below_floor():
        if 1 <= subject.total_cases < rules.min_total_cases:
            return _matched(
                PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR,
                (f"Only {subject.total_cases} evaluated case(s); policy requires at least {rules.min_total_cases}.",),
                ("evidence.evaluated_cases",),
                {"total_cases": subject.total_cases},
                {"total_cases": subject.total_cases},
                {"min_total_cases": rules.min_total_cases},
            )
        return _not_matched(PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR, {"total_cases": subject.total_cases}, {"min_total_cases": rules.min_total_cases})

    def _check_missing_required_evidence():
        missing: list[str] = []
        if subject.candidate_evidence_count == 0:
            missing.append("evidence.candidate")
        if subject.baseline_declared and (subject.baseline_evidence_count == 0 or baseline_pass_rate is None):
            missing.append("evidence.baseline")
        if missing:
            return _matched(
                PolicyRuleId.MISSING_REQUIRED_EVIDENCE,
                ("Required evidence is missing for: " + ", ".join(sorted(missing)) + ".",),
                tuple(sorted(missing)),
                {"candidate_evidence_count": subject.candidate_evidence_count, "baseline_evidence_count": subject.baseline_evidence_count},
                {"candidate_evidence_count": subject.candidate_evidence_count, "baseline_evidence_count": subject.baseline_evidence_count},
                {"candidate_evidence_count": 1},
            )
        return _not_matched(PolicyRuleId.MISSING_REQUIRED_EVIDENCE, {"candidate_evidence_count": subject.candidate_evidence_count, "baseline_evidence_count": subject.baseline_evidence_count})

    def _check_evidence_version_mismatch():
        if subject.evidence_version_mismatches:
            return _matched(
                PolicyRuleId.EVIDENCE_VERSION_MISMATCH,
                ("Evidence references versions outside the decision scope: " + ", ".join(sorted(set(subject.evidence_version_mismatches))) + ".",),
                ("evidence.version_match",),
                {"mismatched_version_ids": sorted(set(subject.evidence_version_mismatches))},
                {"mismatched_version_count": len(set(subject.evidence_version_mismatches))},
                {"mismatched_version_count": 0},
            )
        return _not_matched(PolicyRuleId.EVIDENCE_VERSION_MISMATCH, {"mismatched_version_count": 0}, {"mismatched_version_count": 0})

    def _check_evidence_not_validated():
        if subject.evidence_validation_status != "valid" or subject.evidence_completeness_status != "complete":
            unmet: list[str] = []
            if subject.evidence_validation_status != "valid":
                unmet.append("evidence.validated")
            if subject.evidence_completeness_status != "complete":
                unmet.append("evidence.complete")
            return _matched(
                PolicyRuleId.EVIDENCE_NOT_VALIDATED,
                (f"Evidence validation status is '{subject.evidence_validation_status}' and completeness status is '{subject.evidence_completeness_status}'; a release decision requires validated, complete evidence.",),
                tuple(unmet),
                {"evidence_validation_status": subject.evidence_validation_status, "evidence_completeness_status": subject.evidence_completeness_status},
                {},
                {},
            )
        return _not_matched(PolicyRuleId.EVIDENCE_NOT_VALIDATED)

    def _check_pass_rate_regression():
        if candidate_pass_rate is None:
            return _not_evaluated(PolicyRuleId.PASS_RATE_REGRESSION, "precondition_unmet:no_candidate_pass_rate")
        if baseline_pass_rate is None:
            return _not_evaluated(PolicyRuleId.PASS_RATE_REGRESSION, "precondition_unmet:no_baseline")
        if candidate_pass_rate < baseline_pass_rate - rules.regression_tolerance:
            return _matched(
                PolicyRuleId.PASS_RATE_REGRESSION,
                (f"Candidate pass rate {candidate_pass_rate:.4f} is below the baseline {baseline_pass_rate:.4f} beyond the allowed tolerance {rules.regression_tolerance:.4f}.",),
                (),
                {"candidate_pass_rate": candidate_pass_rate, "baseline_pass_rate": baseline_pass_rate, "tolerance": rules.regression_tolerance},
                {"candidate_pass_rate": candidate_pass_rate},
                {"baseline_pass_rate_less_tolerance": baseline_pass_rate - rules.regression_tolerance},
            )
        return _not_matched(PolicyRuleId.PASS_RATE_REGRESSION, {"candidate_pass_rate": candidate_pass_rate}, {"baseline_pass_rate_less_tolerance": baseline_pass_rate - rules.regression_tolerance})

    def _check_statistical_metric_regression():
        if not rules.block_on_statistical_regression:
            return _not_evaluated(PolicyRuleId.STATISTICAL_METRIC_REGRESSION, "precondition_unmet:rule_disabled")
        if not subject.comparison_regressions:
            return _not_matched(PolicyRuleId.STATISTICAL_METRIC_REGRESSION, {"regression_count": 0}, {"regression_count": 0})
        trusted = tuple(item for item in subject.comparison_regressions if item.metric_name not in untrusted_regressions)
        if not trusted:
            return _not_evaluated(
                PolicyRuleId.STATISTICAL_METRIC_REGRESSION,
                OUT_OF_RANGE_PRECONDITION,
                {"untrusted_regression_count": len(untrusted_regressions)},
                {"untrusted_regression_count": 0},
            )
        reasons = tuple(
            f"Metric '{item.metric_name}' regressed against the baseline: the persisted comparison reports an adjusted p-value of {item.adjusted_p_value:.4f} below the alpha it applied ({item.alpha:.4f})"
            + (f", with a median difference of {item.median_difference:+.4f}" if item.median_difference is not None else "")
            + f" (differential analysis '{item.differential_analysis_id}')."
            for item in trusted
        )
        metrics = {"comparison_regressions": {item.metric_name: {"adjusted_p_value": item.adjusted_p_value, "alpha": item.alpha, "median_difference": item.median_difference, "rank_biserial_correlation": item.rank_biserial_correlation, "baseline_median": item.baseline_median, "candidate_median": item.candidate_median, "differential_analysis_id": item.differential_analysis_id} for item in trusted}}
        observed = {f"{item.metric_name}.adjusted_p_value": item.adjusted_p_value for item in trusted}
        expected = {f"{item.metric_name}.alpha": item.alpha for item in trusted}
        return _matched(PolicyRuleId.STATISTICAL_METRIC_REGRESSION, reasons, tuple(f"metric.regression:{item.metric_name}" for item in trusted), metrics, observed, expected)

    def _check_metric_semantics_missing():
        if not rules.metric_thresholds:
            return _not_evaluated(PolicyRuleId.METRIC_SEMANTICS_MISSING, "precondition_unmet:no_thresholds_configured")
        if undefined:
            return _matched(
                PolicyRuleId.METRIC_SEMANTICS_MISSING,
                tuple(f"Release-critical metric '{name}' has no registered semantics, so its value cannot be interpreted or gated. Declare its unit and direction in evaluation.metric_semantics.METRIC_SEMANTICS." for name in undefined),
                tuple(f"metric.semantics:{name}" for name in undefined),
                {"metrics_without_semantics": undefined, "release_critical_metrics": sorted(set(subject.release_critical_metrics))},
                {"metrics_without_semantics_count": len(undefined)},
                {"metrics_without_semantics_count": 0},
            )
        return _not_matched(PolicyRuleId.METRIC_SEMANTICS_MISSING, {"metrics_without_semantics_count": 0}, {"metrics_without_semantics_count": 0})

    def _check_metric_threshold_missing():
        if not rules.metric_thresholds:
            return _not_evaluated(PolicyRuleId.METRIC_THRESHOLD_MISSING, "precondition_unmet:no_thresholds_configured")
        if missing_thresholds:
            ungated = sorted(set(rules.ungated_metrics))
            return _matched(
                PolicyRuleId.METRIC_THRESHOLD_MISSING,
                tuple(f"Release-critical metric '{name}' is a score but has no threshold, so its value cannot gate this release. Configure a threshold for it or record an explicit waiver in ungated_metrics." for name in missing_thresholds),
                tuple(f"metric.threshold_missing:{name}" for name in missing_thresholds),
                {"release_critical_metrics": sorted(set(subject.release_critical_metrics)), "ungated_metrics": ungated},
                {"missing_threshold_count": len(missing_thresholds)},
                {"missing_threshold_count": 0},
            )
        return _not_matched(PolicyRuleId.METRIC_THRESHOLD_MISSING, {"missing_threshold_count": 0}, {"missing_threshold_count": 0})

    def _check_metric_threshold_not_measured():
        if not rules.metric_thresholds:
            return _not_evaluated(PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED, "precondition_unmet:no_thresholds_configured")
        if unmeasured_threshold_metrics:
            return _matched(
                PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED,
                ("A threshold is configured for metric(s) " + ", ".join(unmeasured_threshold_metrics) + " but no successful measurement was recorded, so the threshold cannot be enforced.",),
                tuple(f"metric.measured:{name}" for name in unmeasured_threshold_metrics),
                {"metric_thresholds": observed_thresholds},
                {"unmeasured_threshold_count": len(unmeasured_threshold_metrics)},
                {"unmeasured_threshold_count": 0},
            )
        return _not_matched(PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED, {"unmeasured_threshold_count": 0}, {"unmeasured_threshold_count": 0}, {"metric_thresholds": observed_thresholds})

    def _check_metric_below_threshold():
        if not rules.metric_thresholds:
            return _not_evaluated(PolicyRuleId.METRIC_BELOW_THRESHOLD, "precondition_unmet:no_thresholds_configured")
        if below_threshold_metrics:
            observed = {}
            expected = {}
            for name in below_threshold_metrics:
                observed[f"{name}.mean_score"] = float(observed_thresholds[name]["mean_score"])
                expected[f"{name}.threshold"] = float(observed_thresholds[name]["threshold"])
            return _matched(
                PolicyRuleId.METRIC_BELOW_THRESHOLD,
                tuple(f"Metric '{name}' averaged {float(observed_thresholds[name]['mean_score']):.4f} over {observed_thresholds[name]['measured_rows']} successful measurement(s) of {observed_thresholds[name]['total_rows']} result row(s), below the required {float(rules.metric_thresholds[name]):.4f}." for name in below_threshold_metrics),
                tuple(f"metric.threshold:{name}" for name in below_threshold_metrics),
                {"metric_thresholds": observed_thresholds},
                observed,
                expected,
            )
        if untrusted_threshold_metrics:
            return _not_evaluated(
                PolicyRuleId.METRIC_BELOW_THRESHOLD,
                OUT_OF_RANGE_PRECONDITION,
                {"untrusted_threshold_count": len(untrusted_threshold_metrics)},
                {"untrusted_threshold_count": 0},
            )
        return _not_matched(PolicyRuleId.METRIC_BELOW_THRESHOLD, {"below_threshold_count": 0}, {"below_threshold_count": 0}, {"metric_thresholds": observed_thresholds})

    def _side_payload(measurement):
        if measurement is None:
            return None
        return {
            "out_of_range_rows": measurement.out_of_range_rows,
            "mean_score": measurement.mean_score,
            "measured_rows": measurement.measured_rows,
            "successful_rows": measurement.successful_row_count,
            "total_rows": measurement.total_rows,
            "failure_kind_counts": dict(measurement.failure_kind_counts),
        }

    def _check_measurement_out_of_range():
        if not out_of_range_metrics:
            return _not_matched(PolicyRuleId.MEASUREMENT_OUT_OF_RANGE, {"out_of_range_metric_count": 0}, {"out_of_range_metric_count": 0})
        regressions_by_name = {item.metric_name: item for item in subject.comparison_regressions}
        reasons: list[str] = []
        details: dict[str, Any] = {}
        observed: dict[str, Any] = {}
        expected: dict[str, Any] = {}
        for name in out_of_range_metrics:
            semantics = semantics_for(name)
            candidate = candidate_out_of_range.get(name)
            baseline = baseline_out_of_range.get(name)
            regression = regressions_by_name.get(name) if name in untrusted_regressions else None
            sides = []
            if candidate is not None:
                sides.append("candidate")
            if baseline is not None:
                sides.append("baseline")
            if regression is not None:
                sides.append("regression")
            reasons.append(
                f"Metric '{name}' has {' and '.join(sides)} evidence outside its declared bounds {semantics.bounds_text}; the measurement is not trustworthy and cannot pass or fail a gate."
            )
            details[name] = {
                "lower_bound": semantics.lower_bound,
                "upper_bound": semantics.upper_bound,
                "candidate": _side_payload(candidate),
                "baseline": _side_payload(baseline),
                "regression": (
                    {"baseline_median": regression.baseline_median, "candidate_median": regression.candidate_median}
                    if regression is not None
                    else None
                ),
            }
            for side, measurement in (("candidate", candidate), ("baseline", baseline)):
                if measurement is None:
                    continue
                observed[f"{name}.{side}.out_of_range_rows"] = measurement.out_of_range_rows
                if measurement.mean_score is not None:
                    observed[f"{name}.{side}.mean_score"] = measurement.mean_score
            if regression is not None:
                for label, median in (("baseline_median", regression.baseline_median), ("candidate_median", regression.candidate_median)):
                    if median is not None:
                        observed[f"{name}.regression.{label}"] = median
            expected[f"{name}.lower_bound"] = semantics.lower_bound
            expected[f"{name}.upper_bound"] = semantics.upper_bound
        return _matched(
            PolicyRuleId.MEASUREMENT_OUT_OF_RANGE,
            tuple(reasons),
            tuple(f"measurement.in_range:{name}" for name in out_of_range_metrics),
            {"out_of_range_measurements": details, "untrusted_regressions": list(untrusted_regressions)},
            observed,
            expected,
        )

    def _check_declared_metric_unmeasured():
        measured_names = {m.metric_name for m in subject.metric_measurements if m.successful_row_count > 0}
        unmeasured = sorted(set(subject.release_critical_metrics) - measured_names)
        if unmeasured:
            return _matched(
                PolicyRuleId.DECLARED_METRIC_UNMEASURED,
                tuple(f"Release-critical metric '{name}' has no successful measurement, so its evidence cannot support this release." for name in unmeasured),
                tuple(f"metric.measured:{name}" for name in unmeasured),
                {"release_critical_metrics": sorted(set(subject.release_critical_metrics)), "measured_metric_names": sorted(measured_names)},
                {"unmeasured_metric_count": len(unmeasured)},
                {"unmeasured_metric_count": 0},
            )
        return _not_matched(PolicyRuleId.DECLARED_METRIC_UNMEASURED, {"unmeasured_metric_count": 0}, {"unmeasured_metric_count": 0})

    def _insufficient(measurements):
        return sorted((m.metric_name, m.successful_row_count, m.total_rows) for m in measurements if m.total_rows > 0 and (m.successful_row_count / m.total_rows < rules.min_measurement_success_ratio))

    def _check_measurement_success_ratio():
        insufficient = _insufficient(subject.metric_measurements)
        if insufficient:
            return _matched(
                PolicyRuleId.MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT,
                tuple(f"Metric '{name}' has {measured} successful measurement(s) out of {total} result row(s), below the required success ratio {rules.min_measurement_success_ratio:.4f}." for name, measured, total in insufficient),
                tuple(f"metric.measurement_ratio:{name}" for name, _x, _y in insufficient),
                {"measurement_success_ratio": {name: {"successful_rows": measured, "total_rows": total} for name, measured, total in insufficient}, "required_ratio": rules.min_measurement_success_ratio},
                {f"{name}.successful_rows": measured for name, measured, _t in insufficient},
                {f"{name}.required_successful_rows": rules.min_measurement_success_ratio * total for name, _m, total in insufficient},
            )
        return _not_matched(PolicyRuleId.MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT)

    def _check_case_coverage():
        coverage = subject.case_measurement_coverage
        if coverage is None:
            return _not_evaluated(PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, "precondition_unmet:no_coverage_reported")
        if coverage.coverage is None:
            return _not_evaluated(PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, "precondition_unmet:no_expected_cases", {"expected_cases": coverage.expected_cases, "measured_cases": coverage.measured_cases})
        observed = {"measured_cases": coverage.measured_cases, "coverage": coverage.coverage}
        expected = {"required_coverage": rules.min_case_measurement_coverage}
        if coverage.coverage < rules.min_case_measurement_coverage:
            reason = (f"{coverage.measured_cases} of {coverage.expected_cases} case(s) carry a usable measurement, below the required coverage {rules.min_case_measurement_coverage:.4f}." + (" Cases without usable measurement: " + ", ".join(coverage.missing_case_ids) + "." if coverage.missing_case_ids else ""),)
            return _matched(PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, reason, tuple(f"case.measured:{c}" for c in coverage.missing_case_ids), {"expected_cases": coverage.expected_cases, "measured_cases": coverage.measured_cases, "required_coverage": rules.min_case_measurement_coverage}, observed, expected)
        return _not_matched(PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, observed, expected)

    def _baseline_precondition(rule_id):
        if not subject.baseline_declared:
            return _not_evaluated(rule_id, "precondition_unmet:no_baseline")
        if subject.baseline_metric_measurements is None:
            return _not_evaluated(rule_id, "precondition_unmet:no_baseline_measurements_reported")
        return None

    def _check_baseline_declared_metric_unmeasured():
        pre = _baseline_precondition(PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED)
        if pre is not None:
            return pre
        assert subject.baseline_metric_measurements is not None
        measured_names = {m.metric_name for m in subject.baseline_metric_measurements if m.successful_row_count > 0}
        unmeasured = sorted(set(subject.release_critical_metrics) - measured_names)
        if unmeasured:
            return _matched(PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED, tuple(f"Baseline release-critical metric '{name}' has no successful measurement, so the comparison cannot rest on it." for name in unmeasured), tuple(f"baseline.metric.measured:{name}" for name in unmeasured), {"baseline_release_critical_metrics": sorted(set(subject.release_critical_metrics)), "baseline_measured_metric_names": sorted(measured_names)}, {"unmeasured_metric_count": len(unmeasured)}, {"unmeasured_metric_count": 0})
        return _not_matched(PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED, {"unmeasured_metric_count": 0}, {"unmeasured_metric_count": 0})

    def _check_baseline_measurement_success_ratio():
        pre = _baseline_precondition(PolicyRuleId.BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT)
        if pre is not None:
            return pre
        assert subject.baseline_metric_measurements is not None
        insufficient = _insufficient(subject.baseline_metric_measurements)
        if insufficient:
            return _matched(PolicyRuleId.BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT, tuple(f"Baseline metric '{name}' has {measured} successful measurement(s) out of {total} result row(s), below the required success ratio {rules.min_measurement_success_ratio:.4f}." for name, measured, total in insufficient), tuple(f"baseline.metric.measurement_ratio:{name}" for name, _x, _y in insufficient), {"baseline_measurement_success_ratio": {name: {"successful_rows": measured, "total_rows": total} for name, measured, total in insufficient}, "required_ratio": rules.min_measurement_success_ratio}, {f"{name}.successful_rows": measured for name, measured, _t in insufficient}, {f"{name}.required_successful_rows": rules.min_measurement_success_ratio * total for name, _m, total in insufficient})
        return _not_matched(PolicyRuleId.BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT)

    def _check_baseline_case_coverage():
        if not subject.baseline_declared:
            return _not_evaluated(PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, "precondition_unmet:no_baseline")
        coverage = subject.baseline_case_measurement_coverage
        if coverage is None:
            return _not_evaluated(PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, "precondition_unmet:no_baseline_coverage_reported")
        if coverage.coverage is None:
            return _not_evaluated(PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, "precondition_unmet:no_expected_cases", {"expected_cases": coverage.expected_cases, "measured_cases": coverage.measured_cases})
        observed = {"measured_cases": coverage.measured_cases, "coverage": coverage.coverage}
        expected = {"required_coverage": rules.min_case_measurement_coverage}
        if coverage.coverage < rules.min_case_measurement_coverage:
            reason = (f"{coverage.measured_cases} of {coverage.expected_cases} baseline case(s) carry a usable measurement, below the required coverage {rules.min_case_measurement_coverage:.4f}." + (" Baseline cases without usable measurement: " + ", ".join(coverage.missing_case_ids) + "." if coverage.missing_case_ids else ""),)
            return _matched(PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, reason, tuple(f"baseline.case.measured:{c}" for c in coverage.missing_case_ids), {"baseline_expected_cases": coverage.expected_cases, "baseline_measured_cases": coverage.measured_cases, "required_coverage": rules.min_case_measurement_coverage}, observed, expected)
        return _not_matched(PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, observed, expected)

    def _dataset_groups():
        unknown = sorted(i.dataset_version_id for i in subject.dataset_case_coverage if i.declared_cases is None or i.declared_cases <= 0)
        mismatched = sorted(i.dataset_version_id for i in subject.dataset_case_coverage if i.declared_cases is not None and i.declared_cases > 0 and i.selected_cases != i.declared_cases)
        incomplete = sorted((i.dataset_version_id, i.declared_cases or 0, i.measured_cases) for i in subject.dataset_case_coverage if i.declared_cases is not None and i.declared_cases > 0 and i.measured_cases < i.declared_cases)
        duplicates = sorted((i.dataset_version_id, c) for i in subject.dataset_case_coverage for c in i.duplicate_case_ids)
        return unknown, mismatched, incomplete, duplicates

    def _dataset_metrics():
        return {"dataset_case_coverage": [item.model_dump(mode="json") for item in subject.dataset_case_coverage]}

    def _check_dataset_population_invalid():
        if not subject.dataset_case_coverage:
            return _not_evaluated(PolicyRuleId.DATASET_CASE_POPULATION_INVALID, "precondition_unmet:no_dataset_coverage_reported")
        unknown, mismatched, _incomplete, duplicates = _dataset_groups()
        if unknown or mismatched or duplicates:
            failures: list[str] = []
            missing: list[str] = []
            for dsid in unknown:
                failures.append(f"Dataset version '{dsid}' does not declare a usable case count, so full coverage cannot be assumed")
                missing.append(f"dataset.case_count:{dsid}")
            for dsid in mismatched:
                failures.append(f"Dataset version '{dsid}' declares a different number of cases than were selected")
                missing.append(f"dataset.selected:{dsid}")
            for dsid, case_id in duplicates:
                failures.append(f"Dataset version '{dsid}' contains duplicate case id '{case_id}'")
                missing.append(f"dataset.duplicate_case:{case_id}")
            return _matched(PolicyRuleId.DATASET_CASE_POPULATION_INVALID, tuple(failures), tuple(missing), _dataset_metrics(), {"invalid_population_count": len(set(unknown) | set(mismatched) | {d for d, _c in duplicates})}, {"invalid_population_count": 0})
        return _not_matched(PolicyRuleId.DATASET_CASE_POPULATION_INVALID, {"invalid_population_count": 0}, {"invalid_population_count": 0})

    def _check_dataset_measurement_incomplete():
        if not subject.dataset_case_coverage:
            return _not_evaluated(PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE, "precondition_unmet:no_dataset_coverage_reported")
        _unknown, _mismatched, incomplete, _duplicates = _dataset_groups()
        if incomplete:
            failures = tuple(f"Dataset version '{dsid}' measured {measured} of {declared} declared cases" for dsid, declared, measured in incomplete)
            missing = tuple(f"dataset.measured:{dsid}" for dsid, _d, _m in incomplete)
            return _matched(PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE, failures, missing, _dataset_metrics(), {f"{dsid}.measured_cases": measured for dsid, _d, measured in incomplete}, {f"{dsid}.declared_cases": declared for dsid, declared, _m in incomplete})
        return _not_matched(PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE, {"incomplete_dataset_count": 0}, {"incomplete_dataset_count": 0})

    def _check_candidate_case_failures():
        if not rules.review_on_candidate_case_failure:
            return _not_evaluated(PolicyRuleId.CANDIDATE_CASE_FAILURES, "precondition_unmet:rule_disabled")
        if subject.failed_cases > 0:
            failure_reason = (
                f"{subject.failed_cases} of {subject.total_cases} candidate case(s) failed. The case pass rate is descriptive under the statistical gate. A human must confirm this is acceptable."
                if gated
                else f"{subject.failed_cases} of {subject.total_cases} candidate case(s) failed, but pass rate did not regress against the baseline. A human must confirm this is acceptable."
            )
            return _matched(PolicyRuleId.CANDIDATE_CASE_FAILURES, (failure_reason,), (), {"failed_cases": subject.failed_cases, "total_cases": subject.total_cases, "candidate_pass_rate": candidate_pass_rate, "baseline_pass_rate": baseline_pass_rate}, {"failed_cases": subject.failed_cases}, {"failed_cases": 0})
        return _not_matched(PolicyRuleId.CANDIDATE_CASE_FAILURES, {"failed_cases": subject.failed_cases}, {"failed_cases": 0})

    def _gate_view():
        gate = rules.statistical_gate
        evidence = subject.statistical_gate
        by_name = {metric.metric_name: metric for metric in (evidence.metrics if evidence is not None else ())}
        view: dict[str, dict[str, Any]] = {}
        for name in sorted(gate.gating_metrics):
            metric = by_name.get(name)
            forced: list[str] = []
            if not subject.baseline_declared:
                forced.append("no_baseline")
            elif metric is None:
                forced.append("no_gate_evidence")
            if name in candidate_out_of_range or name in baseline_out_of_range:
                forced.append("out_of_range_measurement")
            if forced:
                reasons = tuple(forced) + tuple(r for r in (metric.reasons if metric is not None and metric.status == "UNMEASURABLE" else ()) if r not in forced)
                view[name] = {"status": "UNMEASURABLE", "reasons": reasons, "evidence": metric, "regression_detected": False}
            else:
                view[name] = {"status": metric.status, "reasons": tuple(metric.reasons), "evidence": metric, "regression_detected": metric.regression_detected}
        return view

    def _gate_metric_payload(name, item):
        metric = item["evidence"]
        payload = {"status": item["status"], "reasons": list(item["reasons"]), "regression_detected": item["regression_detected"]}
        if metric is not None:
            payload.update({"scale": metric.scale, "method_version": subject.statistical_gate.method_version, "limitations": list(metric.limitations)})
        return payload

    def _gate_numbers(names, view):
        observed: dict[str, Any] = {}
        expected: dict[str, Any] = {}
        for name in names:
            metric = view[name]["evidence"]
            expected[f"{name}.margin"] = rules.statistical_gate.margins[name]
            expected[f"{name}.alpha"] = rules.statistical_gate.alpha
            if metric is None:
                continue
            for key, value in (
                ("estimate", metric.estimate),
                ("lower", metric.lower),
                ("upper", metric.upper),
                ("n_eff", metric.n_pairs),
                ("b", metric.baseline_only),
                ("c", metric.candidate_only),
                ("p_margin_adjusted", metric.p_margin_regression_adjusted),
                ("p_zero_adjusted", metric.p_zero_regression_adjusted),
            ):
                if value is not None:
                    observed[f"{name}.{key}"] = value
        return observed, expected

    def _gate_lists(view):
        return {
            "regression_detected_underpowered": sorted(n for n, i in view.items() if i["status"] == "UNDERPOWERED" and i["regression_detected"]),
            "regression_within_margin": sorted(n for n, i in view.items() if i["status"] == "NON_INFERIOR" and i["regression_detected"]),
        }

    def _check_gate_status(rule_id, status, requirement, describe, require_baseline):
        if require_baseline and not subject.baseline_declared:
            return _not_evaluated(rule_id, "precondition_unmet:no_baseline")
        view = _gate_view()
        names = sorted(n for n, i in view.items() if i["status"] == status)
        metrics = {"statistical_gate": {n: _gate_metric_payload(n, view[n]) for n in sorted(view)}}
        metrics.update(_gate_lists(view))
        observed, expected = _gate_numbers(sorted(view), view)
        if names:
            reason_codes = tuple(sorted({r for n in names for r in view[n]["reasons"]})) if status == "UNMEASURABLE" else ()
            return _matched(
                rule_id,
                tuple(describe(n, view[n]) for n in names),
                tuple(f"{requirement}:{n}" for n in names),
                metrics,
                observed,
                expected,
                reason_codes,
            )
        return _not_matched(rule_id, observed, expected, metrics)

    def _check_metric_meaningful_regression():
        return _check_gate_status(
            PolicyRuleId.METRIC_MEANINGFUL_REGRESSION,
            "MEANINGFUL_REGRESSION",
            "metric.noninferior",
            lambda n, i: f"Metric '{n}' regressed by more than its non-inferiority margin {rules.statistical_gate.margins[n]:g} (Holm-adjusted one-sided p {i['evidence'].p_margin_regression_adjusted:.4f} < alpha {rules.statistical_gate.alpha:g}).",
            True,
        )

    def _check_metric_comparison_unmeasurable():
        return _check_gate_status(
            PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE,
            "UNMEASURABLE",
            "metric.comparable",
            lambda n, i: f"Metric '{n}' cannot be compared with the baseline: {', '.join(i['reasons'])}.",
            False,
        )

    def _check_metric_noninferiority_not_shown():
        return _check_gate_status(
            PolicyRuleId.METRIC_NONINFERIORITY_NOT_SHOWN,
            "UNDERPOWERED",
            "metric.noninferior",
            lambda n, i: f"Non-inferiority of metric '{n}' within margin {rules.statistical_gate.margins[n]:g} was not shown: {', '.join(i['reasons'])}.",
            True,
        )

    def _check_statistical_gate_configuration_invalid():
        gate = rules.statistical_gate
        declared = set(subject.release_critical_metrics)
        undeclared = sorted(set(gate.gating_metrics) - declared)
        without_evaluator = sorted(subject.statistical_gate.metrics_without_evaluator) if subject.statistical_gate is not None else []
        waived = sorted(gate.statistically_ungated_metrics)
        undecided = _undecided_release_critical_metrics(gate, declared)
        observed = {"undeclared_gating_metric_count": len(undeclared), "gating_metric_without_evaluator_count": len(without_evaluator), "undecided_release_critical_metric_count": len(undecided)}
        expected = {"undeclared_gating_metric_count": 0, "gating_metric_without_evaluator_count": 0, "undecided_release_critical_metric_count": 0}
        metrics = {"gating_metrics": sorted(gate.gating_metrics), "statistically_ungated_metrics": waived, "release_critical_metrics": sorted(declared), "undeclared_gating_metrics": undeclared, "metrics_without_evaluator": without_evaluator, "undecided_release_critical_metrics": undecided}
        if undeclared or without_evaluator or undecided:
            reasons = (
                tuple(f"Gating metric '{n}' is not a release-critical metric of the evaluation plan." for n in undeclared)
                + tuple(f"No evaluator in the evaluation plan produces gating metric '{n}'." for n in without_evaluator)
                + tuple(f"Release-critical score metric '{n}' is neither a gating metric nor listed in statistically_ungated_metrics, so a regression in it would go unchecked." for n in undecided)
            )
            missing = (
                tuple(f"statistical_gate.metric_declared:{n}" for n in undeclared)
                + tuple(f"statistical_gate.metric_evaluator:{n}" for n in without_evaluator)
                + tuple(f"statistical_gate.metric_decided:{n}" for n in undecided)
            )
            return _matched(PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID, reasons, missing, metrics, observed, expected)
        return _not_matched(PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID, observed, expected, metrics)

    affected_runs = subject.run_evidence.affected if subject.run_evidence is not None else ()
    runs_with_holes = tuple(run for run in affected_runs if run.completeness != "UNKNOWN")
    unknown_runs = tuple(run for run in affected_runs if run.completeness == "UNKNOWN")
    uncounted_cases = {
        (run.dataset_version_id, run.case_id) for run in runs_with_holes if run.role == "candidate"
    }

    def _run_evidence_missing():
        described = {item.role: item for item in subject.run_evidence.versions} if subject.run_evidence is not None else {}
        candidate = described.get("candidate")
        baseline = described.get("baseline")
        missing = []
        if (
            candidate is None
            or candidate.agent_version_id != subject.candidate_version_id
            or candidate.total_runs != subject.total_cases
        ):
            missing.append("candidate")
        if subject.baseline_declared and (
            baseline is None or baseline.agent_version_id != subject.baseline_version_id or baseline.total_runs == 0
        ):
            missing.append("baseline")
        return missing

    def _run_payload(runs):
        return {
            "versions": [item.model_dump(mode="json") for item in subject.run_evidence.versions] if subject.run_evidence is not None else [],
            "affected_runs": [run.model_dump(mode="json") for run in runs],
        }

    def _check_run_evidence_incomplete():
        undescribed = _run_evidence_missing()
        observed = {"runs_with_holes": len(runs_with_holes), "versions_without_run_evidence": len(undescribed)}
        expected = {"runs_with_holes": 0, "versions_without_run_evidence": 0}
        if not runs_with_holes and not undescribed:
            return _not_matched(PolicyRuleId.RUN_EVIDENCE_INCOMPLETE, observed, expected)
        reasons = tuple(f"The {role} version has no usable evidence about the completeness of its runs." for role in undescribed)
        if runs_with_holes:
            reasons += (
                f"{len(runs_with_holes)} run(s) have missing or contradictory evidence, so they do not count as passed: "
                + describe_affected_runs(runs_with_holes)
                + ".",
            )
        return _matched(
            PolicyRuleId.RUN_EVIDENCE_INCOMPLETE,
            reasons,
            tuple(f"run_evidence:{role}" for role in undescribed) + tuple(f"run.complete:{run.run_id}" for run in runs_with_holes),
            _run_payload(runs_with_holes),
            observed,
            expected,
            (("run_evidence_missing",) if undescribed else ()) + (("run_incomplete",) if runs_with_holes else ()),
        )

    def _check_run_completeness_unknown():
        observed = {"unknown_runs": len(unknown_runs)}
        expected = {"unknown_runs": 0}
        if not unknown_runs:
            return _not_matched(PolicyRuleId.RUN_COMPLETENESS_UNKNOWN, observed, expected)
        return _matched(
            PolicyRuleId.RUN_COMPLETENESS_UNKNOWN,
            (
                f"Nothing proves that {len(unknown_runs)} run(s) are complete. A human must confirm this is acceptable: "
                + describe_affected_runs(unknown_runs)
                + ".",
            ),
            tuple(f"run.completeness:{run.run_id}" for run in unknown_runs),
            _run_payload(unknown_runs),
            observed,
            expected,
            ("run_completeness_unknown",),
        )

    profiles = subject.run_evidence.profiles if subject.run_evidence is not None else None

    def _check_profile_capability_unknown():
        names = PROFILE_CHECK_CAPABILITIES if profiles is None else profiles.unknown_capabilities
        source = "The candidate has no stored profile, which means" if profiles is None else "The candidate profile says"
        observed = {"unknown_capabilities": len(names)}
        expected = {"unknown_capabilities": 0}
        if not names:
            return _not_matched(PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN, observed, expected)
        return _matched(
            PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN,
            (f"{source} UNKNOWN for {', '.join(names)}, so a check may be missing. A human must confirm this is acceptable.",),
            tuple(f"agent_profile.capability:{name}" for name in names),
            {"unknown_capability_names": list(names)},
            observed,
            expected,
            ("profile_capability_unknown",),
        )

    def _check_profile_check_removed():
        if profiles is None:
            return _not_evaluated(PolicyRuleId.PROFILE_CHECK_REMOVED, "precondition_unmet:profile_evidence_missing")
        removed = profiles.removed_checks
        observed = {"removed_checks": len(removed)}
        expected = {"removed_checks": 0}
        if not removed:
            return _not_matched(PolicyRuleId.PROFILE_CHECK_REMOVED, observed, expected)
        return _matched(
            PolicyRuleId.PROFILE_CHECK_REMOVED,
            (
                "The candidate profile no longer selects checks that the baseline profile selects: "
                + ", ".join(f"{item.check} ({', '.join(item.metrics)})" for item in removed)
                + ". A human must confirm this is acceptable.",
            ),
            tuple(f"agent_profile.check:{item.check}" for item in removed),
            {"removed_check_details": [item.model_dump(mode="json") for item in removed]},
            observed,
            expected,
            ("profile_check_removed",),
        )

    def _case_view():
        declared = {risk: 0 for risk in CASE_RISK_LEVELS}
        for item in subject.dataset_classification:
            for risk in CASE_RISK_LEVELS:
                declared[risk] += item.declared(risk)
        view: dict[str, dict[str, int]] = {}
        for risk in CASE_RISK_LEVELS:
            records = [item for item in subject.case_outcomes if item.risk == risk]
            tally = {value: sum(1 for item in records if item.outcome == value) for value in CASE_OUTCOME_VALUES}
            view[risk] = {
                "declared": declared[risk],
                "resolved": tally["PASS"] + tally["FAIL"] - sum(
                    1
                    for item in records
                    if item.outcome == "PASS" and (item.dataset_version_id, item.case_id) in uncounted_cases
                ),
                "missing": declared[risk] - len(records),
                **tally,
            }
        return view

    def _cases(risk, outcome):
        return [item for item in subject.case_outcomes if item.risk == risk and item.outcome == outcome]

    def _case_refs(items):
        return [
            {"dataset_version_id": item.dataset_version_id, "case_id": item.case_id, "case_reason_codes": list(item.reason_codes)}
            for item in items
        ]

    def _check_dataset_not_fully_classified():
        classification = subject.dataset_classification
        rows = [
            {"dataset_version_id": item.dataset_version_id, "classified_cases": item.classified_cases, "unclassified_cases": item.unclassified_cases}
            for item in classification
        ]
        unclassified_total = sum(item.unclassified_cases for item in classification)
        classified_total = sum(item.classified_cases for item in classification)
        observed = {"dataset_count": len(classification), "unclassified_cases": unclassified_total, "classified_cases": classified_total}
        expected = {"unclassified_cases": 0}
        metrics = {"datasets": rows}
        if not classification:
            return _matched(
                PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED,
                ("No case classification evidence was supplied, so the candidate dataset cannot be shown to be fully classified.",),
                ("dataset.classification_evidence",),
                metrics,
                observed,
                expected,
                ("classification_evidence_missing",),
            )
        codes: list[str] = []
        reasons: list[str] = []
        missing: list[str] = []
        for item in classification:
            if item.unclassified_cases > 0:
                reasons.append(f"Dataset version '{item.dataset_version_id}' has {item.unclassified_cases} unclassified case(s); 4.0.0 needs every case classified.")
                missing.append(f"dataset.fully_classified:{item.dataset_version_id}")
        if missing:
            codes.append("unclassified_cases_present")
        if classified_total == 0:
            codes.append("no_classified_cases")
            reasons.append("The candidate datasets declare no classified case.")
            missing.append("dataset.classified_cases")
        if codes:
            return _matched(PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED, tuple(reasons), tuple(missing), metrics, observed, expected, tuple(sorted(codes)))
        return _not_matched(PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED, observed, expected, metrics)

    def _check_case_outcome_failed():
        view = _case_view()
        failed = _cases("HIGH", "FAIL")
        metrics = {"high_risk_failed_cases": _case_refs(failed), "failed_cases_by_risk": {risk: view[risk]["FAIL"] for risk in CASE_RISK_LEVELS}}
        observed = {"HIGH.failed_cases": len(failed)}
        expected = {"HIGH.failed_cases": 0}
        if failed:
            return _matched(
                PolicyRuleId.CASE_OUTCOME_FAILED,
                (f"{len(failed)} HIGH-risk candidate case(s) have a trusted FAIL outcome.",),
                tuple(f"case.not_failed:{item.dataset_version_id}/{item.case_id}" for item in failed),
                metrics,
                observed,
                expected,
                ("high_risk_case_failed",),
            )
        return _not_matched(PolicyRuleId.CASE_OUTCOME_FAILED, observed, expected, metrics)

    def _check_case_review_required():
        review = _cases("HIGH", "REVIEW_REQUIRED")
        metrics = {"high_risk_review_cases": _case_refs(review)}
        observed = {"HIGH.review_required_cases": len(review)}
        expected = {"HIGH.review_required_cases": 0}
        if review:
            return _matched(
                PolicyRuleId.CASE_REVIEW_REQUIRED,
                (f"{len(review)} HIGH-risk candidate case(s) require human review.",),
                tuple(f"case.reviewed:{item.dataset_version_id}/{item.case_id}" for item in review),
                metrics,
                observed,
                expected,
                ("case_review_required",),
            )
        return _not_matched(PolicyRuleId.CASE_REVIEW_REQUIRED, observed, expected, metrics)

    def _check_case_outcome_inconclusive():
        unresolved = _cases("HIGH", "INCONCLUSIVE")
        absent = _case_view()["HIGH"]["missing"]
        metrics = {"high_risk_inconclusive_cases": _case_refs(unresolved), "high_risk_cases_without_outcome": absent}
        observed = {"HIGH.inconclusive_cases": len(unresolved), "HIGH.cases_without_outcome": absent}
        expected = {"HIGH.inconclusive_cases": 0, "HIGH.cases_without_outcome": 0}
        codes = (("unresolved_high_risk_case",) if unresolved else ()) + (("high_risk_case_outcome_missing",) if absent else ())
        if codes:
            reasons = ((f"{len(unresolved)} HIGH-risk candidate case(s) are unresolved (INCONCLUSIVE).",) if unresolved else ()) + (
                (f"{absent} declared HIGH-risk case(s) have no case outcome.",) if absent else ()
            )
            missing = tuple(f"case.resolved:{item.dataset_version_id}/{item.case_id}" for item in unresolved) + (
                ("case.outcome:HIGH",) if absent else ()
            )
            return _matched(PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE, reasons, missing, metrics, observed, expected, codes)
        return _not_matched(PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE, observed, expected, metrics)

    def _check_case_risk_coverage():
        view = _case_view()
        payload: dict[str, dict[str, Any]] = {}
        observed: dict[str, Any] = {}
        expected: dict[str, Any] = {}
        insufficient: list[str] = []
        for risk in CASE_RISK_LEVELS:
            minimum = rules.case_outcomes.minimum_for(risk)
            declared = view[risk]["declared"]
            resolved = view[risk]["resolved"]
            expected[f"{risk}.minimum"] = minimum
            if declared == 0:
                payload[risk] = {"applicable": False, "declared": 0, "resolved": 0, "unresolved": 0, "coverage": None, "minimum": minimum}
                continue
            ratio = resolved / declared
            payload[risk] = {"applicable": True, "declared": declared, "resolved": resolved, "unresolved": declared - resolved, "coverage": ratio, "minimum": minimum}
            observed[f"{risk}.coverage"] = ratio
            if ratio < minimum:
                insufficient.append(risk)
        metrics = {"coverage": payload}
        if insufficient:
            return _matched(
                PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT,
                tuple(
                    f"{risk}-risk resolved-case coverage {payload[risk]['coverage']:.4f} ({payload[risk]['resolved']} of {payload[risk]['declared']}) is below the minimum {payload[risk]['minimum']:g}."
                    for risk in insufficient
                ),
                tuple(f"case.coverage:{risk}" for risk in insufficient),
                metrics,
                observed,
                expected,
                ("risk_coverage_below_minimum",),
            )
        return _not_matched(PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT, observed, expected, metrics)

    checkers = {
        PolicyRuleId.EXECUTION_NOT_COMPLETED: _check_execution_not_completed,
        PolicyRuleId.NO_EVALUATION_RESULTS: _check_no_evaluation_results,
        PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR: _check_evaluation_sample_below_floor,
        PolicyRuleId.MISSING_REQUIRED_EVIDENCE: _check_missing_required_evidence,
        PolicyRuleId.EVIDENCE_VERSION_MISMATCH: _check_evidence_version_mismatch,
        PolicyRuleId.EVIDENCE_NOT_VALIDATED: _check_evidence_not_validated,
        PolicyRuleId.PASS_RATE_REGRESSION: _check_pass_rate_regression,
        PolicyRuleId.STATISTICAL_METRIC_REGRESSION: _check_statistical_metric_regression,
        PolicyRuleId.METRIC_SEMANTICS_MISSING: _check_metric_semantics_missing,
        PolicyRuleId.METRIC_THRESHOLD_MISSING: _check_metric_threshold_missing,
        PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED: _check_metric_threshold_not_measured,
        PolicyRuleId.METRIC_BELOW_THRESHOLD: _check_metric_below_threshold,
        PolicyRuleId.MEASUREMENT_OUT_OF_RANGE: _check_measurement_out_of_range,
        PolicyRuleId.DECLARED_METRIC_UNMEASURED: _check_declared_metric_unmeasured,
        PolicyRuleId.MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT: _check_measurement_success_ratio,
        PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT: _check_case_coverage,
        PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED: _check_baseline_declared_metric_unmeasured,
        PolicyRuleId.BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT: _check_baseline_measurement_success_ratio,
        PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT: _check_baseline_case_coverage,
        PolicyRuleId.DATASET_CASE_POPULATION_INVALID: _check_dataset_population_invalid,
        PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE: _check_dataset_measurement_incomplete,
        PolicyRuleId.CANDIDATE_CASE_FAILURES: _check_candidate_case_failures,
    }
    if gated:
        checkers.update(
            {
                PolicyRuleId.METRIC_MEANINGFUL_REGRESSION: _check_metric_meaningful_regression,
                PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID: _check_statistical_gate_configuration_invalid,
                PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE: _check_metric_comparison_unmeasurable,
                PolicyRuleId.METRIC_NONINFERIORITY_NOT_SHOWN: _check_metric_noninferiority_not_shown,
            }
        )
    if case_semantics:
        checkers.update(
            {
                PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED: _check_dataset_not_fully_classified,
                PolicyRuleId.CASE_OUTCOME_FAILED: _check_case_outcome_failed,
                PolicyRuleId.CASE_REVIEW_REQUIRED: _check_case_review_required,
                PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE: _check_case_outcome_inconclusive,
                PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT: _check_case_risk_coverage,
            }
        )
    if run_semantics:
        def _unused(rule_id, code):
            return lambda: _not_evaluated(rule_id, f"precondition_unmet:{code}")

        checkers[PolicyRuleId.RUN_EVIDENCE_INCOMPLETE] = _check_run_evidence_incomplete
        checkers[PolicyRuleId.RUN_COMPLETENESS_UNKNOWN] = _check_run_completeness_unknown
        checkers[PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN] = _check_profile_capability_unknown
        checkers[PolicyRuleId.PROFILE_CHECK_REMOVED] = _check_profile_check_removed
        if gated:
            for rule_id in (PolicyRuleId.PASS_RATE_REGRESSION, PolicyRuleId.STATISTICAL_METRIC_REGRESSION):
                checkers[rule_id] = _unused(rule_id, "statistical_gate_configured")
        if case_semantics:
            checkers[PolicyRuleId.CANDIDATE_CASE_FAILURES] = _unused(PolicyRuleId.CANDIDATE_CASE_FAILURES, "case_outcomes_configured")
        for rule_id in entry_by_id:
            if rule_id not in checkers and rule_id is not PolicyRuleId.ALL_REQUIREMENTS_SATISFIED:
                checkers[rule_id] = _unused(rule_id, "not_configured")
    checkers = {rule_id: checker for rule_id, checker in checkers.items() if rule_id in entry_by_id}
    if set(checkers) | {PolicyRuleId.ALL_REQUIREMENTS_SATISFIED} != set(entry_by_id):
        raise ValueError(f"the checkers do not cover the {semantics_version} catalog")

    order = rule_evaluation_order if rule_evaluation_order is not None else tuple(e.rule_id for e in entries)
    normalized_order = tuple(PolicyRuleId(r) for r in order)
    if set(normalized_order) != set(entry_by_id) or len(normalized_order) != len(entry_by_id):
        raise ValueError("rule_evaluation_order must contain every catalog rule exactly once")

    findings_by_id: dict[PolicyRuleId, PolicyFinding] = {}
    for rule_id in normalized_order:
        if rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED:
            continue
        findings_by_id[rule_id] = checkers[rule_id]()

    findings = [findings_by_id[entry.rule_id] for entry in entries if entry.rule_id in findings_by_id]
    has_other_matched = any(f.status is PolicyFindingStatus.MATCHED for f in findings)
    all_rule = PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    if has_other_matched:
        all_finding = _not_matched(all_rule)
    elif case_semantics:
        gate_view = _gate_view()
        all_finding = _matched(
            all_rule,
            ("Execution completed, required evidence is present and version-consistent, every gating metric was shown non-inferior to the baseline within its margin, every configured metric threshold was met, every candidate case is classified, no HIGH-risk case failed, awaits review or is unresolved, and every risk level meets its resolved-case coverage minimum.",),
            (),
            {"candidate_pass_rate": candidate_pass_rate, "baseline_pass_rate": baseline_pass_rate, "pass_rate_role": "descriptive", "total_cases": subject.total_cases, "candidate_evidence_count": subject.candidate_evidence_count, "baseline_evidence_count": subject.baseline_evidence_count, "metric_thresholds": observed_thresholds, "statistical_gate": {n: _gate_metric_payload(n, gate_view[n]) for n in sorted(gate_view)}, "statistically_ungated_metrics": sorted(rules.statistical_gate.statistically_ungated_metrics), **_gate_lists(gate_view), "case_outcomes": _case_view(), "case_coverage_minimums": rules.case_outcomes.model_dump(mode="json")},
        )
    elif gated:
        gate_view = _gate_view()
        all_finding = _matched(
            all_rule,
            ("Execution completed, required evidence is present and version-consistent, every gating metric was shown non-inferior to the baseline within its margin, and every configured metric threshold was met.",),
            (),
            {"candidate_pass_rate": candidate_pass_rate, "baseline_pass_rate": baseline_pass_rate, "pass_rate_role": "descriptive", "total_cases": subject.total_cases, "candidate_evidence_count": subject.candidate_evidence_count, "baseline_evidence_count": subject.baseline_evidence_count, "metric_thresholds": observed_thresholds, "statistical_gate": {n: _gate_metric_payload(n, gate_view[n]) for n in sorted(gate_view)}, "statistically_ungated_metrics": sorted(rules.statistical_gate.statistically_ungated_metrics), **_gate_lists(gate_view)},
        )
    else:
        all_finding = _matched(
            all_rule,
            ("Execution completed, required evidence is present and version-consistent, no regression against the baseline was detected, and every configured metric threshold was met.",),
            (),
            {"candidate_pass_rate": candidate_pass_rate, "baseline_pass_rate": baseline_pass_rate, "total_cases": subject.total_cases, "candidate_evidence_count": subject.candidate_evidence_count, "baseline_evidence_count": subject.baseline_evidence_count, "metric_thresholds": observed_thresholds},
        )
    if run_semantics and not has_other_matched:
        all_finding = all_finding.model_copy(
            update={
                "reasons": all_finding.reasons + ("Every run of both versions is complete." if subject.baseline_declared else "Every run is complete.",),
                "metrics": {**all_finding.metrics, **_run_payload(())},
            }
        )
    findings_by_id[all_rule] = all_finding
    findings = [findings_by_id[entry.rule_id] for entry in entries]

    matched_findings = [f for f in findings if f.status is PolicyFindingStatus.MATCHED]

    def _rank(finding):
        level = RUN_EVIDENCE_OUTCOME_ORDER.index(finding.outcome) if run_semantics else outcome_precedence(finding.outcome)
        return level, entry_by_id[finding.rule_id].priority

    primary = min(matched_findings, key=_rank)

    return PolicyEvaluation(
        outcome=primary.outcome,
        rule_id=primary.rule_id,
        category=primary.category,
        reasons=primary.reasons,
        missing_requirements=primary.missing_requirements,
        metrics=primary.metrics,
        findings=tuple(findings),
        decision_semantics_version=semantics_version,
    )


def ensure_policy_version(session, rules: PolicyRules = DEFAULT_RULES):
    """Return the persisted ``PolicyVersion`` for ``rules``, creating it once.

    Uses the existing ``policies`` / ``policy_versions`` tables and their
    repositories. Creating is idempotent on ``(policy_id, version)``, and the
    stored ``content_hash`` is re-verified so a mutated ruleset under an
    unchanged version string is surfaced instead of silently accepted.
    """
    from ai_eval_platform.storage.repositories import (
        PolicyRepository,
        PolicyVersionRepository,
    )

    policies = PolicyRepository(session)
    versions = PolicyVersionRepository(session)

    policy = policies.get_or_create(
        rules.policy_name,
        policy_type="release_gate",
        description=(
            "Deterministic release gate. Outcome is a pure function of a "
            "validated evidence snapshot and this version's rules."
        ),
    )

    expected_hash = rules_content_hash(rules)
    existing = versions.get_by_version(policy.policy_id, rules.policy_version)

    if existing is not None:
        if existing.content_hash is None:
            raise ValueError(
                f"Policy '{rules.policy_name}' version '{rules.policy_version}' "
                "has no content hash; an ambiguous policy identity cannot be "
                "used for a release decision."
            )
        if existing.content_hash != expected_hash:
            raise ValueError(
                f"Policy '{rules.policy_name}' version '{rules.policy_version}' "
                "is already persisted with a different content hash; bump the "
                "policy version instead of mutating an existing one."
            )
        return existing

    from ai_eval_platform.storage.models import PolicyVersion

    return versions.create(
        PolicyVersion(
            policy_id=policy.policy_id,
            version=rules.policy_version,
            rules=rules.model_dump(mode="json"),
            content_hash=expected_hash,
            change_summary="Initial deterministic release gate.",
            created_by="policy.engine",
            is_active=True,
        )
    )


__all__ = [
    "AffectedRun",
    "PROFILE_CHECK_CAPABILITIES",
    "ProfileEvidence",
    "RemovedCheck",
    "RunEvidence",
    "RunEvidenceVersion",
    "describe_affected_runs",
    "CASE_OUTCOME_VALUES",
    "CASE_RISK_LEVELS",
    "GATEABLE_LLM_JUDGE_METRICS",
    "CaseOutcomeRecord",
    "CaseOutcomeRules",
    "DatasetClassificationCounts",
    "CaseMeasurementCoverage",
    "DatasetCaseCoverage",
    "DEFAULT_RULES",
    "MIN_RELEASE_CASES",
    "ExecutionStatus",
    "MetricMeasurement",
    "MetricRegression",
    "PolicyEvaluation",
    "PolicyOutcome",
    "PolicyFinding",
    "PolicyFindingStatus",
    "PolicyRuleCategory",
    "PolicyRuleId",
    "serialize_findings",
    "PolicyRules",
    "PolicySubject",
    "THRESHOLDED_POLICY_VERSION",
    "ENV_CASE_OUTCOMES",
    "ENV_METRIC_THRESHOLDS",
    "ENV_POLICY_VERSION",
    "ENV_REVIEW_ON_CANDIDATE_CASE_FAILURE",
    "ENV_UNGATED_METRICS",
    "canonical_json",
    "ensure_policy_version",
    "evaluate_release_policy",
    "metric_thresholds_from_environment",
    "parse_case_outcomes",
    "parse_metric_thresholds",
    "parse_review_on_candidate_case_failure",
    "parse_ungated_metrics",
    "rules_content_hash",
    "rules_from_environment",
    "decision_semantics_version_for",
]
