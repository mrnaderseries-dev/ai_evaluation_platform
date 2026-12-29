from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PolicyOutcome(StrEnum):
    ALLOWED = "allowed"
    BLOCKED = "blocked"
    REVIEW = "review"
    INCONCLUSIVE = "inconclusive"


class PolicyRuleCategory(StrEnum):
    EXECUTION_INTEGRITY = "execution_integrity"
    EVIDENCE_INTEGRITY = "evidence_integrity"
    REGRESSION_GATE = "regression_gate"
    POLICY_CONFIGURATION = "policy_configuration"
    MEASUREMENT_TRUST = "measurement_trust"
    MEASUREMENT_SUFFICIENCY = "measurement_sufficiency"
    METRIC_GATE_FAILURE = "metric_gate_failure"
    DATASET_INTEGRITY = "dataset_integrity"
    HUMAN_REVIEW = "human_review"
    ACCEPTANCE = "acceptance"
    STATISTICAL_EVIDENCE = "statistical_evidence"


class PolicyRuleId(StrEnum):
    EXECUTION_NOT_COMPLETED = "execution_not_completed"
    NO_EVALUATION_RESULTS = "no_evaluation_results"
    EVALUATION_SAMPLE_BELOW_FLOOR = "evaluation_sample_below_floor"
    MISSING_REQUIRED_EVIDENCE = "missing_required_evidence"
    EVIDENCE_VERSION_MISMATCH = "evidence_version_mismatch"
    EVIDENCE_NOT_VALIDATED = "evidence_not_validated"
    PASS_RATE_REGRESSION = "pass_rate_regression"
    STATISTICAL_METRIC_REGRESSION = "statistical_metric_regression"
    METRIC_SEMANTICS_MISSING = "metric_semantics_missing"
    METRIC_THRESHOLD_MISSING = "metric_threshold_missing"
    MEASUREMENT_OUT_OF_RANGE = "measurement_out_of_range"
    METRIC_THRESHOLD_NOT_MEASURED = "metric_threshold_not_measured"
    METRIC_BELOW_THRESHOLD = "metric_below_threshold"
    DECLARED_METRIC_UNMEASURED = "declared_metric_unmeasured"
    MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT = "measurement_success_ratio_insufficient"
    CASE_MEASUREMENT_COVERAGE_INSUFFICIENT = "case_measurement_coverage_insufficient"
    BASELINE_DECLARED_METRIC_UNMEASURED = "baseline_declared_metric_unmeasured"
    BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT = "baseline_measurement_success_ratio_insufficient"
    BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT = "baseline_case_measurement_coverage_insufficient"
    DATASET_CASE_COVERAGE_INCOMPLETE = "dataset_case_coverage_incomplete"
    DATASET_CASE_POPULATION_INVALID = "dataset_case_population_invalid"
    DATASET_CASE_MEASUREMENT_INCOMPLETE = "dataset_case_measurement_incomplete"
    CANDIDATE_CASE_FAILURES = "candidate_case_failures"
    ALL_REQUIREMENTS_SATISFIED = "all_requirements_satisfied"
    METRIC_MEANINGFUL_REGRESSION = "metric_meaningful_regression"
    STATISTICAL_GATE_CONFIGURATION_INVALID = "statistical_gate_configuration_invalid"
    METRIC_COMPARISON_UNMEASURABLE = "metric_comparison_unmeasurable"
    METRIC_NONINFERIORITY_NOT_SHOWN = "metric_noninferiority_not_shown"
    CASE_OUTCOME_FAILED = "case_outcome_failed"
    CASE_REVIEW_REQUIRED = "case_review_required"
    CASE_OUTCOME_INCONCLUSIVE = "case_outcome_inconclusive"
    CASE_RISK_COVERAGE_INSUFFICIENT = "case_risk_coverage_insufficient"
    DATASET_NOT_FULLY_CLASSIFIED = "dataset_not_fully_classified"
    RUN_EVIDENCE_INCOMPLETE = "run_evidence_incomplete"
    RUN_COMPLETENESS_UNKNOWN = "run_completeness_unknown"
    PROFILE_CAPABILITY_UNKNOWN = "profile_capability_unknown"
    PROFILE_CHECK_REMOVED = "profile_check_removed"


class PolicyFindingStatus(StrEnum):
    MATCHED = "matched"
    NOT_MATCHED = "not_matched"
    NOT_EVALUATED = "not_evaluated"


LEGACY_DECISION_SEMANTICS_VERSION = "1.0.0"
DECISION_SEMANTICS_VERSION = "2.0.0"
STATISTICAL_DECISION_SEMANTICS_VERSION = "3.0.0"
CASE_OUTCOME_DECISION_SEMANTICS_VERSION = "4.0.0"
RUN_EVIDENCE_DECISION_SEMANTICS_VERSION = "5.0.0"
SUPPORTED_DECISION_SEMANTICS_VERSIONS = frozenset(
    {
        LEGACY_DECISION_SEMANTICS_VERSION,
        DECISION_SEMANTICS_VERSION,
        STATISTICAL_DECISION_SEMANTICS_VERSION,
        CASE_OUTCOME_DECISION_SEMANTICS_VERSION,
        RUN_EVIDENCE_DECISION_SEMANTICS_VERSION,
    }
)
DEPLOYABLE_DECISION_SEMANTICS_VERSIONS = frozenset(
    {
        DECISION_SEMANTICS_VERSION,
        STATISTICAL_DECISION_SEMANTICS_VERSION,
        CASE_OUTCOME_DECISION_SEMANTICS_VERSION,
        RUN_EVIDENCE_DECISION_SEMANTICS_VERSION,
    }
)
CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS = frozenset(
    {
        STATISTICAL_DECISION_SEMANTICS_VERSION,
        CASE_OUTCOME_DECISION_SEMANTICS_VERSION,
        RUN_EVIDENCE_DECISION_SEMANTICS_VERSION,
    }
)

_OUTCOME_PRECEDENCE = {
    PolicyOutcome.BLOCKED: 0,
    PolicyOutcome.REVIEW: 1,
    PolicyOutcome.INCONCLUSIVE: 2,
    PolicyOutcome.ALLOWED: 3,
}


def outcome_precedence(outcome: PolicyOutcome) -> int:
    return _OUTCOME_PRECEDENCE[PolicyOutcome(outcome)]


class CatalogEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: PolicyRuleId
    category: PolicyRuleCategory
    outcome: PolicyOutcome
    priority: int


def _entry(rule_id, category, outcome, priority):
    return CatalogEntry(rule_id=rule_id, category=category, outcome=outcome, priority=priority)


_LEGACY_ENTRIES = (
    _entry(PolicyRuleId.EXECUTION_NOT_COMPLETED, PolicyRuleCategory.EXECUTION_INTEGRITY, PolicyOutcome.BLOCKED, 10),
    _entry(PolicyRuleId.NO_EVALUATION_RESULTS, PolicyRuleCategory.EXECUTION_INTEGRITY, PolicyOutcome.BLOCKED, 20),
    _entry(PolicyRuleId.MISSING_REQUIRED_EVIDENCE, PolicyRuleCategory.EVIDENCE_INTEGRITY, PolicyOutcome.BLOCKED, 30),
    _entry(PolicyRuleId.EVIDENCE_VERSION_MISMATCH, PolicyRuleCategory.EVIDENCE_INTEGRITY, PolicyOutcome.BLOCKED, 40),
    _entry(PolicyRuleId.EVIDENCE_NOT_VALIDATED, PolicyRuleCategory.EVIDENCE_INTEGRITY, PolicyOutcome.BLOCKED, 50),
    _entry(PolicyRuleId.PASS_RATE_REGRESSION, PolicyRuleCategory.REGRESSION_GATE, PolicyOutcome.BLOCKED, 60),
    _entry(PolicyRuleId.STATISTICAL_METRIC_REGRESSION, PolicyRuleCategory.REGRESSION_GATE, PolicyOutcome.BLOCKED, 70),
    _entry(PolicyRuleId.METRIC_SEMANTICS_MISSING, PolicyRuleCategory.POLICY_CONFIGURATION, PolicyOutcome.BLOCKED, 80),
    _entry(PolicyRuleId.METRIC_THRESHOLD_MISSING, PolicyRuleCategory.POLICY_CONFIGURATION, PolicyOutcome.BLOCKED, 90),
    _entry(PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 100),
    _entry(PolicyRuleId.METRIC_BELOW_THRESHOLD, PolicyRuleCategory.METRIC_GATE_FAILURE, PolicyOutcome.BLOCKED, 110),
    _entry(PolicyRuleId.DECLARED_METRIC_UNMEASURED, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 120),
    _entry(PolicyRuleId.MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 130),
    _entry(PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 140),
    _entry(PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 150),
    _entry(PolicyRuleId.BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 160),
    _entry(PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.BLOCKED, 170),
    _entry(PolicyRuleId.DATASET_CASE_COVERAGE_INCOMPLETE, PolicyRuleCategory.DATASET_INTEGRITY, PolicyOutcome.BLOCKED, 180),
    _entry(PolicyRuleId.CANDIDATE_CASE_FAILURES, PolicyRuleCategory.HUMAN_REVIEW, PolicyOutcome.REVIEW, 190),
    _entry(PolicyRuleId.ALL_REQUIREMENTS_SATISFIED, PolicyRuleCategory.ACCEPTANCE, PolicyOutcome.ALLOWED, 200),
)

_CURRENT_ENTRIES = tuple(
    CatalogEntry(
        rule_id=entry.rule_id,
        category=entry.category,
        outcome=(
            PolicyOutcome.INCONCLUSIVE
            if entry.rule_id in {
                PolicyRuleId.METRIC_THRESHOLD_NOT_MEASURED,
                PolicyRuleId.DECLARED_METRIC_UNMEASURED,
                PolicyRuleId.MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT,
                PolicyRuleId.CASE_MEASUREMENT_COVERAGE_INSUFFICIENT,
                PolicyRuleId.BASELINE_DECLARED_METRIC_UNMEASURED,
                PolicyRuleId.BASELINE_MEASUREMENT_SUCCESS_RATIO_INSUFFICIENT,
                PolicyRuleId.BASELINE_CASE_MEASUREMENT_COVERAGE_INSUFFICIENT,
            }
            else entry.outcome
        ),
        priority=entry.priority,
    )
    for entry in _LEGACY_ENTRIES
    if entry.rule_id is not PolicyRuleId.DATASET_CASE_COVERAGE_INCOMPLETE
)

_CURRENT_ENTRIES = _CURRENT_ENTRIES[:2] + (
    _entry(PolicyRuleId.EVALUATION_SAMPLE_BELOW_FLOOR, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.INCONCLUSIVE, 25),
) + _CURRENT_ENTRIES[2:]

_insert_at = next(i for i, e in enumerate(_CURRENT_ENTRIES) if e.rule_id is PolicyRuleId.CANDIDATE_CASE_FAILURES)
_CURRENT_ENTRIES = _CURRENT_ENTRIES[:_insert_at] + (
    _entry(PolicyRuleId.DATASET_CASE_POPULATION_INVALID, PolicyRuleCategory.DATASET_INTEGRITY, PolicyOutcome.BLOCKED, 180),
    _entry(PolicyRuleId.DATASET_CASE_MEASUREMENT_INCOMPLETE, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.INCONCLUSIVE, 185),
) + _CURRENT_ENTRIES[_insert_at:]
_CURRENT_ENTRIES = _CURRENT_ENTRIES + (
    _entry(PolicyRuleId.MEASUREMENT_OUT_OF_RANGE, PolicyRuleCategory.MEASUREMENT_TRUST, PolicyOutcome.INCONCLUSIVE, 95),
)
_CURRENT_ENTRIES = tuple(sorted(_CURRENT_ENTRIES, key=lambda e: e.priority))

_RETIRED_IN_STATISTICAL = frozenset({PolicyRuleId.PASS_RATE_REGRESSION, PolicyRuleId.STATISTICAL_METRIC_REGRESSION})

_STATISTICAL_ENTRIES = tuple(
    sorted(
        tuple(entry for entry in _CURRENT_ENTRIES if entry.rule_id not in _RETIRED_IN_STATISTICAL)
        + (
            _entry(PolicyRuleId.METRIC_MEANINGFUL_REGRESSION, PolicyRuleCategory.REGRESSION_GATE, PolicyOutcome.BLOCKED, 60),
            _entry(PolicyRuleId.STATISTICAL_GATE_CONFIGURATION_INVALID, PolicyRuleCategory.POLICY_CONFIGURATION, PolicyOutcome.BLOCKED, 85),
            _entry(PolicyRuleId.METRIC_COMPARISON_UNMEASURABLE, PolicyRuleCategory.MEASUREMENT_TRUST, PolicyOutcome.INCONCLUSIVE, 97),
            _entry(PolicyRuleId.METRIC_NONINFERIORITY_NOT_SHOWN, PolicyRuleCategory.STATISTICAL_EVIDENCE, PolicyOutcome.INCONCLUSIVE, 135),
        ),
        key=lambda e: e.priority,
    )
)

_RETIRED_IN_CASE_OUTCOME = frozenset({PolicyRuleId.CANDIDATE_CASE_FAILURES})

_CASE_OUTCOME_ENTRIES = tuple(
    sorted(
        tuple(entry for entry in _STATISTICAL_ENTRIES if entry.rule_id not in _RETIRED_IN_CASE_OUTCOME)
        + (
            _entry(PolicyRuleId.DATASET_NOT_FULLY_CLASSIFIED, PolicyRuleCategory.DATASET_INTEGRITY, PolicyOutcome.BLOCKED, 175),
            _entry(PolicyRuleId.CASE_OUTCOME_FAILED, PolicyRuleCategory.HUMAN_REVIEW, PolicyOutcome.BLOCKED, 187),
            _entry(PolicyRuleId.CASE_REVIEW_REQUIRED, PolicyRuleCategory.HUMAN_REVIEW, PolicyOutcome.REVIEW, 191),
            _entry(PolicyRuleId.CASE_OUTCOME_INCONCLUSIVE, PolicyRuleCategory.MEASUREMENT_TRUST, PolicyOutcome.INCONCLUSIVE, 192),
            _entry(PolicyRuleId.CASE_RISK_COVERAGE_INSUFFICIENT, PolicyRuleCategory.MEASUREMENT_SUFFICIENCY, PolicyOutcome.INCONCLUSIVE, 193),
        ),
        key=lambda e: e.priority,
    )
)

_RUN_EVIDENCE_ENTRIES = tuple(
    sorted(
        tuple(
            {
                entry.rule_id: entry
                for entry in _CURRENT_ENTRIES + _STATISTICAL_ENTRIES + _CASE_OUTCOME_ENTRIES
            }.values()
        )
        + (
            _entry(PolicyRuleId.RUN_EVIDENCE_INCOMPLETE, PolicyRuleCategory.EVIDENCE_INTEGRITY, PolicyOutcome.INCONCLUSIVE, 55),
            _entry(PolicyRuleId.RUN_COMPLETENESS_UNKNOWN, PolicyRuleCategory.HUMAN_REVIEW, PolicyOutcome.REVIEW, 195),
            _entry(PolicyRuleId.PROFILE_CAPABILITY_UNKNOWN, PolicyRuleCategory.HUMAN_REVIEW, PolicyOutcome.REVIEW, 196),
            _entry(PolicyRuleId.PROFILE_CHECK_REMOVED, PolicyRuleCategory.HUMAN_REVIEW, PolicyOutcome.REVIEW, 197),
        ),
        key=lambda e: e.priority,
    )
)

_CATALOGS = {
    LEGACY_DECISION_SEMANTICS_VERSION: _LEGACY_ENTRIES,
    DECISION_SEMANTICS_VERSION: _CURRENT_ENTRIES,
    STATISTICAL_DECISION_SEMANTICS_VERSION: _STATISTICAL_ENTRIES,
    CASE_OUTCOME_DECISION_SEMANTICS_VERSION: _CASE_OUTCOME_ENTRIES,
    RUN_EVIDENCE_DECISION_SEMANTICS_VERSION: _RUN_EVIDENCE_ENTRIES,
}


def catalog_for_version(version: str) -> tuple[CatalogEntry, ...]:
    try:
        return _CATALOGS[version]
    except KeyError:
        raise ValueError(f"Unknown decision semantics version '{version}'.") from None


def catalog_entry(rule_id: PolicyRuleId, version: str = DECISION_SEMANTICS_VERSION) -> CatalogEntry:
    for entry in catalog_for_version(version):
        if entry.rule_id is PolicyRuleId(rule_id):
            return entry
    raise ValueError(f"Rule '{rule_id}' is not defined in semantics version '{version}'.")


def outcome_for(rule_id: PolicyRuleId, version: str = DECISION_SEMANTICS_VERSION) -> PolicyOutcome:
    return catalog_entry(PolicyRuleId(rule_id), version).outcome


def category_for(rule_id: PolicyRuleId, version: str = DECISION_SEMANTICS_VERSION) -> PolicyRuleCategory:
    return catalog_entry(PolicyRuleId(rule_id), version).category


def priority_for(rule_id: PolicyRuleId, version: str = DECISION_SEMANTICS_VERSION) -> int:
    return catalog_entry(PolicyRuleId(rule_id), version).priority


def _numeric_leaves(payload: Any, prefix: str = "") -> dict[str, float]:
    result: dict[str, float] = {}
    if isinstance(payload, dict):
        for key in sorted(payload, key=str):
            child = f"{prefix}.{key}" if prefix else str(key)
            result.update(_numeric_leaves(payload[key], child))
    elif isinstance(payload, (list, tuple)):
        for index, item in enumerate(payload):
            result.update(_numeric_leaves(item, f"{prefix}[{index}]"))
    elif isinstance(payload, bool):
        return result
    elif isinstance(payload, (int, float)):
        result[prefix] = float(payload) if isinstance(payload, float) else payload
    return result


class PolicyFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: PolicyRuleId
    category: PolicyRuleCategory
    outcome: PolicyOutcome
    status: PolicyFindingStatus
    reason_codes: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    missing_requirements: tuple[str, ...] = ()
    metrics: dict[str, Any] = Field(default_factory=dict)
    observed: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _status_rules(self) -> "PolicyFinding":
        if self.status is PolicyFindingStatus.NOT_EVALUATED and not self.reason_codes:
            raise ValueError("not_evaluated findings must carry a reason code")
        return self

    def trace_dict(self) -> dict[str, Any]:
        observed = _numeric_leaves(self.metrics)
        for key, value in sorted(_numeric_leaves(self.observed).items()):
            observed[key] = value
        return {
            "rule_id": str(self.rule_id.value),
            "category": str(self.category.value),
            "outcome": str(self.outcome.value),
            "status": str(self.status.value),
            "reason_codes": list(self.reason_codes),
            "observed": dict(sorted(observed.items())),
            "expected": dict(sorted(_numeric_leaves(self.expected).items())),
        }


def serialize_findings(findings) -> str:
    payload = [finding.trace_dict() for finding in findings]
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


__all__ = [
    "CASE_OUTCOME_DECISION_SEMANTICS_VERSION",
    "CATALOG_CHECKED_DECISION_SEMANTICS_VERSIONS",
    "DECISION_SEMANTICS_VERSION",
    "DEPLOYABLE_DECISION_SEMANTICS_VERSIONS",
    "LEGACY_DECISION_SEMANTICS_VERSION",
    "RUN_EVIDENCE_DECISION_SEMANTICS_VERSION",
    "STATISTICAL_DECISION_SEMANTICS_VERSION",
    "SUPPORTED_DECISION_SEMANTICS_VERSIONS",
    "CatalogEntry",
    "PolicyFinding",
    "PolicyFindingStatus",
    "PolicyOutcome",
    "PolicyRuleCategory",
    "PolicyRuleId",
    "catalog_entry",
    "catalog_for_version",
    "category_for",
    "outcome_for",
    "outcome_precedence",
    "priority_for",
    "serialize_findings",
]
