from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from enum import StrEnum
from itertools import combinations
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.domain import (
    CASE_CRITERIA_METADATA_KEY,
    EvaluationCriteria,
)
from ai_eval_platform.storage.repositories import (
    DatasetVersionRepository,
    EvaluationCaseRepository,
)

from .status import lifecycle_status


class QualityStatus(StrEnum):
    PASS = "pass"
    WARNING = "warning"
    FAIL = "fail"
    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


class QualitySeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFORMATION = "information"


class QualityFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check_id: str = Field(min_length=1)
    severity: QualitySeverity
    status: QualityStatus
    description: str = Field(min_length=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    affected_case_count: int = Field(default=0, ge=0)
    affected_case_ids: tuple[str, ...] = ()
    metric_value: float | None = None
    threshold: float | None = None
    limitations: tuple[str, ...] = ()
    recommended_remediation: str | None = None


class DatasetQualityReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: str = Field(min_length=1)
    dataset_id: str | None = None
    lifecycle_state: str | None = None
    profile_name: str = Field(min_length=1)
    profile_version: str = Field(min_length=1)
    case_count: int = Field(ge=0)
    overall_status: QualityStatus
    findings: tuple[QualityFinding, ...] = Field(min_length=1)
    limitations: tuple[str, ...] = ()

    def status_counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in QualityStatus}
        for finding in self.findings:
            counts[finding.status.value] += 1
        return counts

    def findings_for(self, status: QualityStatus) -> tuple[QualityFinding, ...]:
        return tuple(
            finding for finding in self.findings if finding.status is status
        )


class DatasetQualityProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    expected_answer_policy: Literal["required", "recommended", "optional"] = (
        "recommended"
    )
    recommended_criteria_fields: tuple[str, ...] = ()
    minimum_recommended_cases: int = Field(default=5, ge=1)
    near_duplicate_threshold: float = Field(default=0.9, gt=0.0, le=1.0)
    near_duplicate_max_cases: int = Field(default=2000, ge=1)
    minimum_normalized_entropy: float = Field(default=0.5, ge=0.0, le=1.0)
    expected_task_types: tuple[str, ...] = ()
    duplicate_expected_answer_check: bool = True

    @field_validator("recommended_criteria_fields", "expected_task_types")
    @classmethod
    def values_must_be_non_blank(
        cls, values: tuple[str, ...]
    ) -> tuple[str, ...]:
        cleaned: list[str] = []
        for value in values:
            if not isinstance(value, str) or not value.strip():
                raise ValueError("profile values must be non-empty strings")
            cleaned.append(value.strip())
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("profile values must be unique")
        return tuple(cleaned)

    @model_validator(mode="after")
    def check_expected_answer_policy(self) -> "DatasetQualityProfile":
        if (
            self.expected_answer_policy == "optional"
            and "expected_answer" in self.recommended_criteria_fields
        ):
            raise ValueError(
                "expected_answer cannot be recommended as a criteria field while "
                "the expected-answer policy is optional"
            )
        return self


GENERAL_PROFILE = DatasetQualityProfile(
    name="general",
    version="1",
    description=(
        "Structural, completeness, duplicate and distribution checks that apply "
        "to any question-and-answer evaluation dataset."
    ),
)

QUESTION_ANSWER_PROFILE = DatasetQualityProfile(
    name="question_answer",
    version="1",
    description=(
        "A dataset whose cases are expected to carry a reference answer for "
        "answer-quality metrics."
    ),
    expected_answer_policy="required",
)

RAG_PROFILE = DatasetQualityProfile(
    name="rag",
    version="1",
    description=(
        "A retrieval-augmented dataset. Context-source expectations are reported "
        "as a warning when absent because not every case must declare them."
    ),
    expected_answer_policy="recommended",
    recommended_criteria_fields=("expected_context_sources",),
)

AGENT_TASK_PROFILE = DatasetQualityProfile(
    name="agent_task",
    version="1",
    description=(
        "An agent-task dataset. A reference answer is optional because success "
        "may be defined by task-specific criteria."
    ),
    expected_answer_policy="optional",
)

TOOL_USE_PROFILE = DatasetQualityProfile(
    name="tool_use",
    version="1",
    description=(
        "A tool-use dataset. Tool expectations are recommended so tool_usage "
        "evidence is measurable rather than unavailable."
    ),
    expected_answer_policy="recommended",
    recommended_criteria_fields=("required_tools",),
)

CLASSIFICATION_PROFILE = DatasetQualityProfile(
    name="classification",
    version="1",
    description=(
        "A classification dataset. A reference label is required and duplicate "
        "labels are expected, so duplicate-answer detection is not applicable."
    ),
    expected_answer_policy="required",
    duplicate_expected_answer_check=False,
)

QUALITY_PROFILES: dict[str, DatasetQualityProfile] = {
    profile.name: profile
    for profile in (
        GENERAL_PROFILE,
        QUESTION_ANSWER_PROFILE,
        RAG_PROFILE,
        AGENT_TASK_PROFILE,
        TOOL_USE_PROFILE,
        CLASSIFICATION_PROFILE,
    )
}

_CRITERIA_FIELDS = frozenset(
    {
        "required_tools",
        "forbidden_tools",
        "expected_arguments",
        "max_latency_ms",
        "expected_context_sources",
    }
)

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_MAX_LISTED_CASES = 100
_MAX_LISTED_PAIRS = 20


def resolve_profile(
    profile: DatasetQualityProfile | str | None,
) -> DatasetQualityProfile:
    if profile is None:
        return GENERAL_PROFILE
    if isinstance(profile, DatasetQualityProfile):
        return profile
    if not isinstance(profile, str):
        raise TypeError("profile must be a DatasetQualityProfile, string or None")
    key = profile.strip()
    if key in QUALITY_PROFILES:
        return QUALITY_PROFILES[key]
    if "@" in key:
        name, version = key.rsplit("@", 1)
        candidate = QUALITY_PROFILES.get(name)
        if candidate is not None and candidate.version == version:
            return candidate
    raise ValueError(
        f"unknown dataset quality profile {profile!r}; known profiles: "
        + ", ".join(sorted(QUALITY_PROFILES))
    )


def _metadata(case: Any) -> dict[str, Any]:
    value = getattr(case, "metadata_json", None)
    return dict(value) if isinstance(value, dict) else {}


def _case_reference(case: Any) -> str:
    external = getattr(case, "external_case_id", None)
    if isinstance(external, str) and external.strip():
        return external.strip()
    return str(getattr(case, "case_id", "<unknown>"))


def _case_attributes(case: Any) -> dict[str, Any]:
    return {
        "external_case_id": getattr(case, "external_case_id", None),
        "question": getattr(case, "question", None),
        "expected_answer": getattr(case, "expected_answer", None),
        "task_type": getattr(case, "task_type", None),
        "difficulty": getattr(case, "difficulty", None),
        "metadata": _metadata(case),
    }


def _case_fingerprint(case: Any) -> str:
    payload = json.dumps(
        _case_attributes(case),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalize_text(value: str) -> str:
    return " ".join(_TOKEN_PATTERN.findall(value.casefold()))


def _tokens(value: str) -> frozenset[str]:
    return frozenset(_TOKEN_PATTERN.findall(value.casefold()))


def _sample(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(values[:_MAX_LISTED_CASES])


def _entropy(counts: Mapping[str, int]) -> tuple[float, float]:
    total = sum(counts.values())
    if total <= 0:
        return 0.0, 0.0
    entropy = -sum(
        (count / total) * math.log2(count / total)
        for count in counts.values()
        if count > 0
    )
    maximum = math.log2(len(counts)) if len(counts) > 1 else 0.0
    normalized = entropy / maximum if maximum > 0.0 else 0.0
    return entropy, normalized


def _distribution(values: Sequence[str]) -> tuple[dict[str, int], dict[str, float]]:
    counts = Counter(values)
    total = sum(counts.values())
    percentages = {
        key: round(count / total, 6)
        for key, count in sorted(counts.items())
    }
    return dict(sorted(counts.items())), percentages


def _grouped_questions(
    cases: Sequence[Any],
    *,
    normalized: bool,
) -> list[tuple[str, tuple[str, ...]]]:
    groups: dict[str, list[str]] = {}
    for case in cases:
        question = getattr(case, "question", None)
        if not isinstance(question, str) or not question.strip():
            continue
        key = _normalize_text(question) if normalized else question.strip()
        groups.setdefault(key, []).append(_case_reference(case))
    return [
        (key, tuple(references))
        for key, references in sorted(groups.items())
        if len(references) > 1
    ]


def _structural_findings(cases: Sequence[Any]) -> list[QualityFinding]:
    invalid_questions: list[str] = []
    invalid_types: list[str] = []
    invalid_metadata: list[str] = []
    invalid_criteria: list[str] = []
    blank_external_ids: list[str] = []

    for case in cases:
        reference = _case_reference(case)
        question = getattr(case, "question", None)
        if not isinstance(question, str) or not question.strip():
            invalid_questions.append(reference)

        for field in ("external_case_id", "expected_answer", "task_type", "difficulty"):
            value = getattr(case, field, None)
            if value is not None and not isinstance(value, str):
                invalid_types.append(reference)
                break

        external = getattr(case, "external_case_id", None)
        if isinstance(external, str) and not external.strip():
            blank_external_ids.append(reference)

        metadata = getattr(case, "metadata_json", None)
        if metadata is not None and not isinstance(metadata, dict):
            invalid_metadata.append(reference)
            continue

        try:
            EvaluationCriteria.from_case_metadata(
                metadata or {},
                expected_output=getattr(case, "expected_answer", None),
            )
        except ValueError:
            invalid_criteria.append(reference)

    failures = (
        ("invalid_question", "Question is missing or blank", invalid_questions),
        ("invalid_field_type", "A case field has an invalid type", invalid_types),
        ("invalid_metadata", "Case metadata is not a mapping", invalid_metadata),
        (
            "invalid_evaluation_criteria",
            "The reserved evaluation criteria declaration is invalid",
            invalid_criteria,
        ),
        (
            "blank_external_identifier",
            "An external identifier is present but blank",
            blank_external_ids,
        ),
    )

    findings: list[QualityFinding] = []
    for check, description, affected in failures:
        unique = sorted(set(affected))
        findings.append(
            QualityFinding(
                check_id=f"structural.{check}",
                severity=QualitySeverity.ERROR if unique else QualitySeverity.INFORMATION,
                status=QualityStatus.FAIL if unique else QualityStatus.PASS,
                description=description if unique else f"{description}: none found",
                evidence={"affected_samples": _sample(unique)},
                affected_case_count=len(unique),
                affected_case_ids=tuple(unique[:100]),
                limitations=(
                    (
                        "The listed case identifiers are capped; the affected count "
                        "is the complete count."
                    )
                    if len(unique) > 100
                    else ()
                ),
                recommended_remediation=(
                    "Correct or remove the affected cases before finalization."
                    if unique
                    else None
                ),
            )
        )
    return findings


def _answer_finding(
    cases: Sequence[Any],
    profile: DatasetQualityProfile,
) -> QualityFinding:
    missing: list[str] = []
    blank: list[str] = []
    for case in cases:
        reference = _case_reference(case)
        answer = getattr(case, "expected_answer", None)
        if answer is None:
            missing.append(reference)
        elif not isinstance(answer, str):
            blank.append(reference)
        elif not answer.strip():
            blank.append(reference)

    if blank:
        status = QualityStatus.FAIL
        severity = QualitySeverity.ERROR
        description = "One or more expected answers are present but blank"
        affected = sorted(set(blank + missing))
    elif missing:
        affected = sorted(set(missing))
        if profile.expected_answer_policy == "required":
            status = QualityStatus.FAIL
            severity = QualitySeverity.ERROR
            description = "Expected answers are required by this profile but missing"
        elif profile.expected_answer_policy == "recommended":
            status = QualityStatus.WARNING
            severity = QualitySeverity.WARNING
            description = "Some cases have no expected answer"
        else:
            status = QualityStatus.NOT_APPLICABLE
            severity = QualitySeverity.INFORMATION
            description = "Expected answers are optional for this profile"
    else:
        affected = []
        status = QualityStatus.PASS
        severity = QualitySeverity.INFORMATION
        description = "Every case has a non-blank expected answer"

    return QualityFinding(
        check_id="completeness.expected_answer",
        severity=severity,
        status=status,
        description=description,
        evidence={
            "missing_count": len(missing),
            "blank_count": len(blank),
            "observed_count": len(cases) - len(missing),
            "policy": profile.expected_answer_policy,
            "affected_samples": _sample(affected),
        },
        affected_case_count=len(affected),
        affected_case_ids=tuple(affected[:100]),
        threshold=(
            1.0
            if profile.expected_answer_policy == "required"
            else None
        ),
        limitations=(
            "An expected answer is not the only possible definition of task success.",
        ),
        recommended_remediation=(
            "Supply reference answers, or use a profile that does not require them."
            if affected
            else None
        ),
    )


def _metadata_completeness_findings(
    cases: Sequence[Any],
    profile: DatasetQualityProfile,
) -> list[QualityFinding]:
    identifiers = [
        _case_reference(case)
        for case in cases
        if not isinstance(getattr(case, "external_case_id", None), str)
        or not str(getattr(case, "external_case_id", "")).strip()
    ]
    task_types = [
        _case_reference(case)
        for case in cases
        if not isinstance(getattr(case, "task_type", None), str)
        or not str(getattr(case, "task_type", "")).strip()
    ]
    findings = [
        QualityFinding(
            check_id="completeness.external_identifier",
            severity=QualitySeverity.WARNING if identifiers else QualitySeverity.INFORMATION,
            status=QualityStatus.WARNING if identifiers else QualityStatus.PASS,
            description=(
                "Some cases have no external identifier"
                if identifiers
                else "Every case has an external identifier"
            ),
            evidence={
                "missing_count": len(identifiers),
                "affected_samples": _sample(sorted(set(identifiers))),
            },
            affected_case_count=len(set(identifiers)),
            affected_case_ids=tuple(sorted(set(identifiers))[:100]),
            limitations=(
                "External identifiers are not required by the storage contract, but "
                "they are required for stable version-to-version case matching.",
            ),
            recommended_remediation=(
                "Assign stable external identifiers before comparing dataset versions."
                if identifiers
                else None
            ),
        ),
        QualityFinding(
            check_id="completeness.task_type",
            severity=QualitySeverity.WARNING if task_types else QualitySeverity.INFORMATION,
            status=QualityStatus.WARNING if task_types else QualityStatus.PASS,
            description=(
                "Some cases have no task type"
                if task_types
                else "Every case has a task type"
            ),
            evidence={
                "missing_count": len(task_types),
                "affected_samples": _sample(sorted(set(task_types))),
            },
            affected_case_count=len(set(task_types)),
            affected_case_ids=tuple(sorted(set(task_types))[:100]),
            limitations=(
                "Task type is optional in storage; its absence prevents task-level "
                "coverage and balance analysis.",
            ),
            recommended_remediation=(
                "Declare a task type for the affected cases."
                if task_types
                else None
            ),
        ),
    ]

    criteria_missing: dict[str, list[str]] = {
        field: [] for field in profile.recommended_criteria_fields
    }
    for case in cases:
        metadata = _metadata(case)
        payload = metadata.get(CASE_CRITERIA_METADATA_KEY)
        for field in profile.recommended_criteria_fields:
            if field not in _CRITERIA_FIELDS:
                continue
            if not isinstance(payload, Mapping):
                criteria_missing[field].append(_case_reference(case))
                continue
            value = payload.get(field)
            if value in (None, "", [], {}):
                criteria_missing[field].append(_case_reference(case))

    for field, affected in criteria_missing.items():
        if field not in _CRITERIA_FIELDS:
            findings.append(
                QualityFinding(
                    check_id=f"profile.unknown_criteria.{field}",
                    severity=QualitySeverity.WARNING,
                    status=QualityStatus.UNKNOWN,
                    description=(
                        f"Profile '{profile.name}' declares unknown criteria field "
                        f"'{field}'"
                    ),
                    evidence={"field": field},
                    limitations=("The profile cannot enforce an unknown criteria field.",),
                )
            )
            continue

        unique = sorted(set(affected))
        findings.append(
            QualityFinding(
                check_id=f"completeness.criteria.{field}",
                severity=(
                    QualitySeverity.WARNING if unique else QualitySeverity.INFORMATION
                ),
                status=QualityStatus.WARNING if unique else QualityStatus.PASS,
                description=(
                    f"Some cases do not declare recommended criteria field '{field}'"
                    if unique
                    else f"Every case declares recommended criteria field '{field}'"
                ),
                evidence={
                    "criteria_field": field,
                    "missing_count": len(unique),
                    "affected_samples": _sample(unique),
                },
                affected_case_count=len(unique),
                affected_case_ids=tuple(unique[:100]),
                limitations=(
                    "This is a profile recommendation, not a storage requirement.",
                ),
                recommended_remediation=(
                    f"Declare '{CASE_CRITERIA_METADATA_KEY}.{field}' where it applies."
                    if unique
                    else None
                ),
            )
        )
    return findings


def _duplicate_findings(
    cases: Sequence[Any],
    profile: DatasetQualityProfile,
) -> list[QualityFinding]:
    external_groups: dict[str, list[str]] = {}
    for case in cases:
        external = getattr(case, "external_case_id", None)
        if isinstance(external, str) and external.strip():
            external_groups.setdefault(external.strip(), []).append(
                str(getattr(case, "case_id", "<unknown>"))
            )
    duplicate_external = {
        key: values for key, values in external_groups.items() if len(values) > 1
    }

    findings = [
        QualityFinding(
            check_id="duplicates.external_identifier",
            severity=(
                QualitySeverity.ERROR if duplicate_external else QualitySeverity.INFORMATION
            ),
            status=QualityStatus.FAIL if duplicate_external else QualityStatus.PASS,
            description=(
                "External identifiers are not unique"
                if duplicate_external
                else "External identifiers are unique"
            ),
            evidence={
                "duplicate_group_count": len(duplicate_external),
                "duplicate_samples": dict(list(sorted(duplicate_external.items()))[:20]),
            },
            affected_case_count=sum(len(values) for values in duplicate_external.values()),
            affected_case_ids=tuple(
                sorted(
                    {
                        case_id
                        for values in duplicate_external.values()
                        for case_id in values
                    }
                )[:100]
            ),
            recommended_remediation=(
                "Assign a unique external identifier to each case."
                if duplicate_external
                else None
            ),
        )
    ]

    exact_groups = _grouped_questions(cases, normalized=True)
    exact_affected = sorted(
        {reference for _, references in exact_groups for reference in references}
    )
    findings.append(
        QualityFinding(
            check_id="duplicates.exact_question",
            severity=(
                QualitySeverity.WARNING if exact_groups else QualitySeverity.INFORMATION
            ),
            status=QualityStatus.WARNING if exact_groups else QualityStatus.PASS,
            description=(
                "Normalized duplicate questions were found"
                if exact_groups
                else "No normalized duplicate questions were found"
            ),
            evidence={
                "duplicate_group_count": len(exact_groups),
                "group_sizes": [len(references) for _, references in exact_groups[:20]],
                "affected_samples": _sample(exact_affected),
            },
            affected_case_count=len(exact_affected),
            affected_case_ids=tuple(exact_affected[:100]),
            limitations=(
                "Comparison is case-insensitive and punctuation-insensitive; it is "
                "not a semantic duplicate claim.",
                "Duplicate records are reported, never deleted or modified.",
            ),
            recommended_remediation=(
                "Review the duplicate groups and decide whether each repetition is "
                "intentional."
                if exact_groups
                else None
            ),
        )
    )

    if len(cases) > profile.near_duplicate_max_cases:
        findings.append(
            QualityFinding(
                check_id="duplicates.near_question",
                severity=QualitySeverity.INFORMATION,
                status=QualityStatus.UNKNOWN,
                description="Near-duplicate comparison was not run",
                evidence={
                    "case_count": len(cases),
                    "maximum_cases": profile.near_duplicate_max_cases,
                },
                limitations=(
                    "The bounded pairwise comparison limit was exceeded; no "
                    "near-duplicate conclusion is made.",
                ),
                recommended_remediation=(
                    "Run an indexed similarity job for a larger dataset."
                ),
            )
        )
    else:
        tokenized: list[tuple[str, frozenset[str]]] = []
        for case in cases:
            question = getattr(case, "question", None)
            if not isinstance(question, str) or not question.strip():
                continue
            tokens = _tokens(question)
            if len(tokens) < 2:
                continue
            tokenized.append((_case_reference(case), tokens))

        pairs: list[tuple[str, str, float]] = []
        for (left_ref, left), (right_ref, right) in combinations(tokenized, 2):
            if left == right:
                continue
            union = left | right
            if not union:
                continue
            similarity = len(left & right) / len(union)
            if similarity >= profile.near_duplicate_threshold:
                pairs.append((left_ref, right_ref, round(similarity, 6)))

        affected = sorted(
            {reference for left, right, _ in pairs for reference in (left, right)}
        )
        findings.append(
            QualityFinding(
                check_id="duplicates.near_question",
                severity=QualitySeverity.WARNING if pairs else QualitySeverity.INFORMATION,
                status=QualityStatus.WARNING if pairs else QualityStatus.PASS,
                description=(
                    "Near-duplicate questions were found"
                    if pairs
                    else "No near-duplicate questions were found"
                ),
                evidence={
                    "pair_count": len(pairs),
                    "pair_samples": pairs[:_MAX_LISTED_PAIRS],
                    "threshold": profile.near_duplicate_threshold,
                },
                affected_case_count=len(affected),
                affected_case_ids=tuple(affected[:100]),
                metric_value=profile.near_duplicate_threshold,
                threshold=profile.near_duplicate_threshold,
                limitations=(
                    "Similarity is token-set Jaccard similarity, not semantic "
                    "equivalence.",
                    "Pairs are reported, never merged or deleted.",
                ),
                recommended_remediation=(
                    "Review near-duplicate pairs for accidental repetition."
                    if pairs
                    else None
                ),
            )
        )

    answer_groups: list[tuple[str, tuple[str, ...]]] = []
    if profile.duplicate_expected_answer_check:
        answer_groups = _grouped_questions(
            [
                type(
                    "AnswerCase",
                    (),
                    {
                        "question": getattr(case, "expected_answer", None),
                        "external_case_id": getattr(case, "external_case_id", None),
                        "case_id": getattr(case, "case_id", None),
                    },
                )()
                for case in cases
            ],
            normalized=True,
        )
    answer_affected = sorted(
        {reference for _, references in answer_groups for reference in references}
    )
    findings.append(
        QualityFinding(
            check_id="duplicates.expected_answer",
            severity=(
                QualitySeverity.WARNING
                if answer_affected
                else QualitySeverity.INFORMATION
            ),
            status=(
                QualityStatus.NOT_APPLICABLE
                if not profile.duplicate_expected_answer_check
                else (
                    QualityStatus.WARNING
                    if answer_affected
                    else QualityStatus.PASS
                )
            ),
            description=(
                "Duplicate-answer detection is not applicable to this profile"
                if not profile.duplicate_expected_answer_check
                else (
                    "Normalized duplicate expected answers were found"
                    if answer_affected
                    else "No normalized duplicate expected answers were found"
                )
            ),
            evidence={
                "duplicate_group_count": len(answer_groups),
                "affected_samples": _sample(answer_affected),
            },
            affected_case_count=len(answer_affected),
            affected_case_ids=tuple(answer_affected[:100]),
            limitations=(
                "Repeated labels can be valid, especially for classification data; "
                "this check is informational and profile-controlled.",
            ),
            recommended_remediation=(
                "Review repeated answers where the question is also repeated."
                if answer_affected
                else None
            ),
        )
    )
    return findings


def _distribution_finding(
    check_id: str,
    label: str,
    values: Sequence[str],
    *,
    missing_count: int,
    total_cases: int,
    profile: DatasetQualityProfile,
    expected_values: Sequence[str] = (),
) -> list[QualityFinding]:
    counts, percentages = _distribution(values)
    entropy, normalized_entropy = _entropy(counts)
    minimum_share = min(percentages.values()) if percentages else None
    maximum_share = max(percentages.values()) if percentages else None
    findings: list[QualityFinding] = []

    if not counts:
        findings.append(
            QualityFinding(
                check_id=check_id,
                severity=QualitySeverity.WARNING,
                status=QualityStatus.UNKNOWN,
                description=f"{label} distribution cannot be computed",
                evidence={"missing_count": missing_count, "case_count": total_cases},
                metric_value=None,
                limitations=(
                    f"No usable {label.lower()} values are present.",
                ),
                recommended_remediation=f"Declare {label.lower()} values for the cases.",
            )
        )
    else:
        imbalanced = (
            len(counts) > 1
            and normalized_entropy < profile.minimum_normalized_entropy
        )
        findings.append(
            QualityFinding(
                check_id=check_id,
                severity=(
                    QualitySeverity.WARNING
                    if imbalanced
                    else QualitySeverity.INFORMATION
                ),
                status=QualityStatus.WARNING if imbalanced else QualityStatus.PASS,
                description=(
                    f"{label} distribution is concentrated"
                    if imbalanced
                    else f"{label} distribution was computed"
                ),
                evidence={
                    "counts": counts,
                    "percentages": percentages,
                    "missing_count": missing_count,
                    "category_count": len(counts),
                    "minimum_share": minimum_share,
                    "maximum_share": maximum_share,
                },
                metric_value=normalized_entropy,
                threshold=profile.minimum_normalized_entropy,
                limitations=tuple(
                    value
                    for value in (
                        "Normalized Shannon entropy is descriptive and does not define "
                        "a required distribution by itself.",
                        (
                            "A single category produces zero entropy; the check is "
                            "not treated as imbalance without a second category."
                        )
                        if len(counts) == 1
                        else None,
                    )
                    if value is not None
                ),
                recommended_remediation=(
                    "Review whether the under-represented categories are intentional."
                    if imbalanced
                    else None
                ),
            )
        )

    expected = tuple(value.strip() for value in expected_values if value.strip())
    if expected:
        missing_categories = sorted(set(expected) - set(counts))
        findings.append(
            QualityFinding(
                check_id=f"{check_id}.coverage",
                severity=(
                    QualitySeverity.WARNING
                    if missing_categories
                    else QualitySeverity.INFORMATION
                ),
                status=(
                    QualityStatus.WARNING
                    if missing_categories
                    else QualityStatus.PASS
                ),
                description=(
                    "Expected categories are missing"
                    if missing_categories
                    else "Every expected category is represented"
                ),
                evidence={
                    "expected": list(expected),
                    "missing": missing_categories,
                    "observed": sorted(counts),
                },
                affected_case_count=0,
                limitations=(
                    "Coverage is against the profile's declared category set, not an "
                    "external target population.",
                ),
                recommended_remediation=(
                    "Add representative cases for the missing categories, or revise "
                    "the profile expectation."
                    if missing_categories
                    else None
                ),
            )
        )
    return findings


def _distribution_findings(
    cases: Sequence[Any],
    profile: DatasetQualityProfile,
) -> list[QualityFinding]:
    task_values = [
        str(getattr(case, "task_type", "")).strip()
        for case in cases
        if isinstance(getattr(case, "task_type", None), str)
        and str(getattr(case, "task_type", "")).strip()
    ]
    missing_task_types = len(cases) - len(task_values)
    difficulty_values = [
        str(getattr(case, "difficulty", "")).strip()
        for case in cases
        if isinstance(getattr(case, "difficulty", None), str)
        and str(getattr(case, "difficulty", "")).strip()
    ]
    missing_difficulties = len(cases) - len(difficulty_values)

    findings: list[QualityFinding] = []
    if not cases:
        findings.append(
            QualityFinding(
                check_id="distribution.dataset_size",
                severity=QualitySeverity.ERROR,
                status=QualityStatus.FAIL,
                description="A dataset with no cases cannot be assessed",
                evidence={"case_count": 0},
                recommended_remediation="Add cases before finalizing the dataset.",
            )
        )
    elif len(cases) < profile.minimum_recommended_cases:
        findings.append(
            QualityFinding(
                check_id="distribution.dataset_size",
                severity=QualitySeverity.WARNING,
                status=QualityStatus.WARNING,
                description="Dataset size is below the profile recommendation",
                evidence={
                    "case_count": len(cases),
                    "minimum_recommended_cases": profile.minimum_recommended_cases,
                },
                metric_value=float(len(cases)),
                threshold=float(profile.minimum_recommended_cases),
                limitations=(
                    "This is a recommendation, not the release policy's case floor.",
                ),
            )
        )
    else:
        findings.append(
            QualityFinding(
                check_id="distribution.dataset_size",
                severity=QualitySeverity.INFORMATION,
                status=QualityStatus.PASS,
                description="Dataset size meets the profile recommendation",
                evidence={
                    "case_count": len(cases),
                    "minimum_recommended_cases": profile.minimum_recommended_cases,
                },
                metric_value=float(len(cases)),
                threshold=float(profile.minimum_recommended_cases),
            )
        )

    findings.extend(
        _distribution_finding(
            "distribution.task_type",
            "Task-type",
            task_values,
            missing_count=missing_task_types,
            total_cases=len(cases),
            profile=profile,
            expected_values=profile.expected_task_types,
        )
    )
    findings.extend(
        _distribution_finding(
            "distribution.difficulty",
            "Difficulty",
            difficulty_values,
            missing_count=missing_difficulties,
            total_cases=len(cases),
            profile=profile,
        )
    )

    if profile.name == "classification":
        label_values = [
            str(getattr(case, "expected_answer", "")).strip()
            for case in cases
            if isinstance(getattr(case, "expected_answer", None), str)
            and str(getattr(case, "expected_answer", "")).strip()
        ]
        findings.extend(
            _distribution_finding(
                "distribution.class_label",
                "Class-label",
                label_values,
                missing_count=len(cases) - len(label_values),
                total_cases=len(cases),
                profile=profile,
            )
        )
    return findings


def _semantic_findings(
    cases: Sequence[Any],
    profile: DatasetQualityProfile,
) -> list[QualityFinding]:
    missing_answers = sum(
        1
        for case in cases
        if not isinstance(getattr(case, "expected_answer", None), str)
        or not str(getattr(case, "expected_answer", "")).strip()
    )
    return [
        QualityFinding(
            check_id="semantic.answer_presence",
            severity=QualitySeverity.INFORMATION,
            status=(
                QualityStatus.NOT_APPLICABLE
                if missing_answers == len(cases)
                else QualityStatus.PASS
            ),
            description=(
                "Semantic answer quality cannot be assessed without reference answers"
                if missing_answers == len(cases)
                else "Reference answers are available for optional human or judge review"
            ),
            evidence={
                "missing_answer_count": missing_answers,
                "case_count": len(cases),
            },
            limitations=(
                "No correctness, ambiguity, faithfulness or label-agreement judgement "
                "is made by this deterministic check.",
            ),
        ),
        QualityFinding(
            check_id="semantic.paraphrase_duplicates",
            severity=QualitySeverity.INFORMATION,
            status=QualityStatus.NOT_APPLICABLE,
            description="Semantic paraphrase duplicates were not assessed",
            evidence={"case_count": len(cases)},
            limitations=(
                "No embedding model or paid judge is required or assumed; token-set "
                "near-duplicates are reported separately.",
            ),
        ),
        QualityFinding(
            check_id="semantic.contamination",
            severity=QualitySeverity.INFORMATION,
            status=QualityStatus.NOT_APPLICABLE,
            description="Contamination and leakage were not assessed",
            evidence={},
            limitations=(
                "No training corpus, reference split or external benchmark overlap "
                "inventory is available in the workspace.",
            ),
        ),
        QualityFinding(
            check_id="representativeness.target_population",
            severity=QualitySeverity.INFORMATION,
            status=QualityStatus.NOT_APPLICABLE,
            description="Representativeness was not assessed",
            evidence={"profile": profile.name},
            limitations=(
                "No target population, sampling frame or reference distribution is "
                "declared, so representativeness cannot be claimed.",
            ),
        ),
    ]


def _overall_status(findings: Sequence[QualityFinding]) -> QualityStatus:
    statuses = {finding.status for finding in findings}
    if QualityStatus.FAIL in statuses:
        return QualityStatus.FAIL
    if QualityStatus.WARNING in statuses:
        return QualityStatus.WARNING
    if QualityStatus.UNKNOWN in statuses:
        return QualityStatus.UNKNOWN
    if QualityStatus.PASS in statuses:
        return QualityStatus.PASS
    return QualityStatus.NOT_APPLICABLE


def evaluate_dataset_quality(
    cases: Sequence[Any],
    *,
    dataset_version_id: str,
    dataset_id: str | None = None,
    lifecycle_state: str | None = None,
    profile: DatasetQualityProfile | str | None = None,
) -> DatasetQualityReport:
    if not isinstance(dataset_version_id, str) or not dataset_version_id.strip():
        raise ValueError("dataset_version_id must not be empty")
    selected = resolve_profile(profile)
    rows = list(cases)
    findings: list[QualityFinding] = []
    findings.extend(_structural_findings(rows))
    findings.append(_answer_finding(rows, selected))
    findings.extend(_metadata_completeness_findings(rows, selected))
    findings.extend(_duplicate_findings(rows, selected))
    findings.extend(_distribution_findings(rows, selected))
    findings.extend(_semantic_findings(rows, selected))

    limitations = [
        "Quality checks are deterministic and application-level.",
        "A passing quality report is not proof of correctness, fairness or "
        "representativeness.",
        "No records are deleted, merged or rewritten by this assessment.",
    ]
    if len(rows) > selected.near_duplicate_max_cases:
        limitations.append(
            "Near-duplicate comparison was skipped because the bounded case limit "
            "was exceeded."
        )

    return DatasetQualityReport(
        dataset_version_id=dataset_version_id,
        dataset_id=dataset_id,
        lifecycle_state=lifecycle_state,
        profile_name=selected.name,
        profile_version=selected.version,
        case_count=len(rows),
        overall_status=_overall_status(findings),
        findings=tuple(findings),
        limitations=tuple(limitations),
    )


class DatasetQualityService:
    def __init__(
        self,
        *,
        session_factory: Callable[[], AbstractContextManager[Session]],
    ) -> None:
        self._session_factory = session_factory

    def evaluate(
        self,
        dataset_version_id: str,
        *,
        profile: DatasetQualityProfile | str | None = None,
    ) -> DatasetQualityReport:
        with self._session_factory() as session:
            version = DatasetVersionRepository(session).get_required(
                dataset_version_id
            )
            cases = EvaluationCaseRepository(session).list_for_dataset(
                dataset_version_id
            )
            return evaluate_dataset_quality(
                cases,
                dataset_version_id=str(version.dataset_version_id),
                dataset_id=str(version.dataset_id),
                lifecycle_state=lifecycle_status(version),
                profile=profile,
            )


__all__ = [
    "AGENT_TASK_PROFILE",
    "CLASSIFICATION_PROFILE",
    "DatasetQualityProfile",
    "DatasetQualityReport",
    "DatasetQualityService",
    "GENERAL_PROFILE",
    "QUALITY_PROFILES",
    "QUESTION_ANSWER_PROFILE",
    "QualityFinding",
    "QualitySeverity",
    "QualityStatus",
    "RAG_PROFILE",
    "TOOL_USE_PROFILE",
    "evaluate_dataset_quality",
    "resolve_profile",
]
