from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import DatasetVersion
from ai_eval_platform.storage.repositories import (
    DatasetVersionRepository,
    EvaluationCaseRepository,
)

from .lifecycle import compute_content_hash
from .quality import (
    DatasetQualityProfile,
    DatasetQualityReport,
    QualityStatus,
    evaluate_dataset_quality,
    resolve_profile,
)
from .status import lifecycle_status

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")


class CaseChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    change_type: Literal["added", "removed", "modified"]
    case_key: str = Field(min_length=1)
    baseline_case_id: str | None = None
    candidate_case_id: str | None = None
    baseline_external_case_id: str | None = None
    candidate_external_case_id: str | None = None
    baseline_fingerprint: str | None = None
    candidate_fingerprint: str | None = None


class QualityFindingChange(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check_id: str = Field(min_length=1)
    baseline_status: QualityStatus
    candidate_status: QualityStatus
    baseline_metric_value: float | None = None
    candidate_metric_value: float | None = None
    metric_value_delta: float | None = None


class DatasetVersionComparison(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_id: str = Field(min_length=1)
    baseline_dataset_version_id: str = Field(min_length=1)
    candidate_dataset_version_id: str = Field(min_length=1)
    baseline_version: str = Field(min_length=1)
    candidate_version: str = Field(min_length=1)
    baseline_lifecycle_state: str
    candidate_lifecycle_state: str
    baseline_case_count: int = Field(ge=0)
    candidate_case_count: int = Field(ge=0)
    added_case_count: int = Field(ge=0)
    removed_case_count: int = Field(ge=0)
    modified_case_count: int = Field(ge=0)
    unchanged_case_count: int = Field(ge=0)
    changes: tuple[CaseChange, ...] = ()
    distribution_changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    completeness_changes: dict[str, dict[str, Any]] = Field(default_factory=dict)
    baseline_computed_content_hash: str = Field(min_length=64)
    candidate_computed_content_hash: str = Field(min_length=64)
    baseline_stored_content_hash: str | None = None
    candidate_stored_content_hash: str | None = None
    baseline_stored_hash_matches: bool | None = None
    candidate_stored_hash_matches: bool | None = None
    baseline_quality: DatasetQualityReport
    candidate_quality: DatasetQualityReport
    quality_finding_changes: tuple[QualityFindingChange, ...] = ()
    limitations: tuple[str, ...] = ()


def _metadata(case: Any) -> dict[str, Any]:
    value = getattr(case, "metadata_json", None)
    return dict(value) if isinstance(value, dict) else {}


def _canonical_case(case: Any) -> str:
    return json.dumps(
        {
            "external_case_id": getattr(case, "external_case_id", None),
            "question": getattr(case, "question", None),
            "expected_answer": getattr(case, "expected_answer", None),
            "task_type": getattr(case, "task_type", None),
            "difficulty": getattr(case, "difficulty", None),
            "metadata": _metadata(case),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=str,
    )


def _fingerprint(case: Any) -> str:
    return hashlib.sha256(_canonical_case(case).encode("utf-8")).hexdigest()


def _normalized_question(case: Any) -> str:
    question = getattr(case, "question", None)
    if not isinstance(question, str):
        return ""
    return " ".join(_TOKEN_PATTERN.findall(question.casefold()))


def _case_keys(cases: Sequence[Any]) -> dict[str, Any]:
    externally_keyed: dict[str, list[Any]] = {}
    for case in cases:
        external = getattr(case, "external_case_id", None)
        if isinstance(external, str) and external.strip():
            externally_keyed.setdefault(external.strip(), []).append(case)

    result: dict[str, Any] = {}
    for key, group in externally_keyed.items():
        if len(group) == 1:
            result[f"external:{key}"] = group[0]
        else:
            for case in group:
                result[f"external:{key}#{getattr(case, 'case_id', '<unknown>')}"] = case
    for case in cases:
        external = getattr(case, "external_case_id", None)
        if isinstance(external, str) and external.strip():
            continue
        result[f"content:{_fingerprint(case)}"] = case
    return result


def _distribution(cases: Sequence[Any], field: str) -> dict[str, Any]:
    values = [
        str(getattr(case, field, "")).strip()
        for case in cases
        if isinstance(getattr(case, field, None), str)
        and str(getattr(case, field, "")).strip()
    ]
    counts = Counter(values)
    total = len(values)
    return {
        "counts": dict(sorted(counts.items())),
        "percentages": {
            key: round(count / total, 6)
            for key, count in sorted(counts.items())
        },
        "missing_count": len(cases) - total,
        "case_count": len(cases),
    }


def _distribution_change(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    baseline_counts = baseline["counts"]
    candidate_counts = candidate["counts"]
    keys = sorted(set(baseline_counts) | set(candidate_counts))
    baseline_percentages = baseline["percentages"]
    candidate_percentages = candidate["percentages"]
    return {
        "baseline_counts": baseline_counts,
        "candidate_counts": candidate_counts,
        "count_deltas": {
            key: candidate_counts.get(key, 0) - baseline_counts.get(key, 0)
            for key in keys
        },
        "percentage_point_deltas": {
            key: round(
                candidate_percentages.get(key, 0.0)
                - baseline_percentages.get(key, 0.0),
                6,
            )
            for key in keys
        },
        "baseline_missing_count": baseline["missing_count"],
        "candidate_missing_count": candidate["missing_count"],
        "missing_count_delta": (
            candidate["missing_count"] - baseline["missing_count"]
        ),
    }


def _completeness(cases: Sequence[Any]) -> dict[str, Any]:
    missing_answers = sum(
        1
        for case in cases
        if not isinstance(getattr(case, "expected_answer", None), str)
        or not str(getattr(case, "expected_answer", "")).strip()
    )
    missing_external_ids = sum(
        1
        for case in cases
        if not isinstance(getattr(case, "external_case_id", None), str)
        or not str(getattr(case, "external_case_id", "")).strip()
    )
    missing_task_types = sum(
        1
        for case in cases
        if not isinstance(getattr(case, "task_type", None), str)
        or not str(getattr(case, "task_type", "")).strip()
    )
    question_counts = Counter(
        _normalized_question(case)
        for case in cases
        if _normalized_question(case)
    )
    duplicate_question_groups = sum(
        1 for count in question_counts.values() if count > 1
    )
    return {
        "case_count": len(cases),
        "missing_expected_answer_count": missing_answers,
        "missing_external_identifier_count": missing_external_ids,
        "missing_task_type_count": missing_task_types,
        "duplicate_normalized_question_group_count": duplicate_question_groups,
    }


def _completeness_change(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    return {
        key: {
            "baseline": baseline[key],
            "candidate": candidate[key],
            "delta": candidate[key] - baseline[key],
        }
        for key in baseline
        if baseline[key] != candidate[key]
    }


def _quality_changes(
    baseline: DatasetQualityReport,
    candidate: DatasetQualityReport,
) -> tuple[QualityFindingChange, ...]:
    baseline_by_check = {finding.check_id: finding for finding in baseline.findings}
    candidate_by_check = {finding.check_id: finding for finding in candidate.findings}
    changes: list[QualityFindingChange] = []
    for check_id in sorted(set(baseline_by_check) | set(candidate_by_check)):
        before = baseline_by_check.get(check_id)
        after = candidate_by_check.get(check_id)
        if before is None or after is None:
            continue
        delta = None
        if before.metric_value is not None and after.metric_value is not None:
            delta = round(after.metric_value - before.metric_value, 6)
        if before.status is after.status and delta in (None, 0.0):
            continue
        changes.append(
            QualityFindingChange(
                check_id=check_id,
                baseline_status=before.status,
                candidate_status=after.status,
                baseline_metric_value=before.metric_value,
                candidate_metric_value=after.metric_value,
                metric_value_delta=delta,
            )
        )
    return tuple(changes)


def compare_dataset_versions(
    baseline_version: DatasetVersion,
    baseline_cases: Sequence[Any],
    candidate_version: DatasetVersion,
    candidate_cases: Sequence[Any],
    *,
    profile: DatasetQualityProfile | str | None = None,
) -> DatasetVersionComparison:
    if str(baseline_version.dataset_id) != str(candidate_version.dataset_id):
        raise ValueError(
            "dataset version comparison requires versions of the same dataset"
        )
    if str(baseline_version.dataset_version_id) == str(
        candidate_version.dataset_version_id
    ):
        raise ValueError("baseline and candidate dataset versions must differ")

    selected = resolve_profile(profile)
    baseline_rows = list(baseline_cases)
    candidate_rows = list(candidate_cases)
    baseline_keys = _case_keys(baseline_rows)
    candidate_keys = _case_keys(candidate_rows)

    changes: list[CaseChange] = []
    for key in sorted(set(baseline_keys) | set(candidate_keys)):
        before = baseline_keys.get(key)
        after = candidate_keys.get(key)
        if before is None:
            changes.append(
                CaseChange(
                    change_type="added",
                    case_key=key,
                    candidate_case_id=getattr(after, "case_id", None),
                    candidate_external_case_id=getattr(
                        after, "external_case_id", None
                    ),
                    candidate_fingerprint=_fingerprint(after),
                )
            )
            continue
        if after is None:
            changes.append(
                CaseChange(
                    change_type="removed",
                    case_key=key,
                    baseline_case_id=getattr(before, "case_id", None),
                    baseline_external_case_id=getattr(
                        before, "external_case_id", None
                    ),
                    baseline_fingerprint=_fingerprint(before),
                )
            )
            continue
        before_fingerprint = _fingerprint(before)
        after_fingerprint = _fingerprint(after)
        if before_fingerprint != after_fingerprint:
            changes.append(
                CaseChange(
                    change_type="modified",
                    case_key=key,
                    baseline_case_id=getattr(before, "case_id", None),
                    candidate_case_id=getattr(after, "case_id", None),
                    baseline_external_case_id=getattr(
                        before, "external_case_id", None
                    ),
                    candidate_external_case_id=getattr(
                        after, "external_case_id", None
                    ),
                    baseline_fingerprint=before_fingerprint,
                    candidate_fingerprint=after_fingerprint,
                )
            )

    baseline_hash = compute_content_hash(baseline_rows)
    candidate_hash = compute_content_hash(candidate_rows)
    baseline_stored = baseline_version.content_hash
    candidate_stored = candidate_version.content_hash

    baseline_quality = evaluate_dataset_quality(
        baseline_rows,
        dataset_version_id=str(baseline_version.dataset_version_id),
        dataset_id=str(baseline_version.dataset_id),
        lifecycle_state=lifecycle_status(baseline_version),
        profile=selected,
    )
    candidate_quality = evaluate_dataset_quality(
        candidate_rows,
        dataset_version_id=str(candidate_version.dataset_version_id),
        dataset_id=str(candidate_version.dataset_id),
        lifecycle_state=lifecycle_status(candidate_version),
        profile=selected,
    )

    limitations = [
        "Comparison is based on the current persisted content of both versions.",
        "No historical quality result is invented or reused.",
        "Cases without an external identifier are matched by exact content; an "
        "edited case without an external identifier appears as one removal and one "
        "addition.",
        "Distribution changes are descriptive and do not imply causation or "
        "performance regression.",
    ]

    return DatasetVersionComparison(
        dataset_id=str(baseline_version.dataset_id),
        baseline_dataset_version_id=str(baseline_version.dataset_version_id),
        candidate_dataset_version_id=str(candidate_version.dataset_version_id),
        baseline_version=str(baseline_version.version),
        candidate_version=str(candidate_version.version),
        baseline_lifecycle_state=lifecycle_status(baseline_version),
        candidate_lifecycle_state=lifecycle_status(candidate_version),
        baseline_case_count=len(baseline_rows),
        candidate_case_count=len(candidate_rows),
        added_case_count=sum(
            1 for change in changes if change.change_type == "added"
        ),
        removed_case_count=sum(
            1 for change in changes if change.change_type == "removed"
        ),
        modified_case_count=sum(
            1 for change in changes if change.change_type == "modified"
        ),
        unchanged_case_count=len(
            set(baseline_keys) & set(candidate_keys)
        )
        - sum(1 for change in changes if change.change_type == "modified"),
        changes=tuple(changes),
        distribution_changes={
            "task_type": _distribution_change(
                _distribution(baseline_rows, "task_type"),
                _distribution(candidate_rows, "task_type"),
            ),
            "difficulty": _distribution_change(
                _distribution(baseline_rows, "difficulty"),
                _distribution(candidate_rows, "difficulty"),
            ),
        },
        completeness_changes=_completeness_change(
            _completeness(baseline_rows),
            _completeness(candidate_rows),
        ),
        baseline_computed_content_hash=baseline_hash,
        candidate_computed_content_hash=candidate_hash,
        baseline_stored_content_hash=baseline_stored,
        candidate_stored_content_hash=candidate_stored,
        baseline_stored_hash_matches=(
            baseline_stored == baseline_hash if baseline_stored is not None else None
        ),
        candidate_stored_hash_matches=(
            candidate_stored == candidate_hash if candidate_stored is not None else None
        ),
        baseline_quality=baseline_quality,
        candidate_quality=candidate_quality,
        quality_finding_changes=_quality_changes(
            baseline_quality, candidate_quality
        ),
        limitations=tuple(limitations),
    )


class DatasetVersionComparisonService:
    def __init__(
        self,
        *,
        session_factory: Callable[[], AbstractContextManager[Session]],
    ) -> None:
        self._session_factory = session_factory

    def compare(
        self,
        baseline_dataset_version_id: str,
        candidate_dataset_version_id: str,
        *,
        profile: DatasetQualityProfile | str | None = None,
    ) -> DatasetVersionComparison:
        if baseline_dataset_version_id == candidate_dataset_version_id:
            raise ValueError("baseline and candidate dataset versions must differ")
        with self._session_factory() as session:
            versions = DatasetVersionRepository(session)
            cases = EvaluationCaseRepository(session)
            baseline_version = versions.get_required(baseline_dataset_version_id)
            candidate_version = versions.get_required(candidate_dataset_version_id)
            return compare_dataset_versions(
                baseline_version,
                cases.list_for_dataset(baseline_dataset_version_id),
                candidate_version,
                cases.list_for_dataset(candidate_dataset_version_id),
                profile=profile,
            )


__all__ = [
    "CaseChange",
    "DatasetVersionComparison",
    "DatasetVersionComparisonService",
    "QualityFindingChange",
    "compare_dataset_versions",
]
