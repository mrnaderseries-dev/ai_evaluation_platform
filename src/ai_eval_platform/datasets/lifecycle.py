from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.cases.classification import (
    CaseClassificationError,
    parse_case_classification,
)
from ai_eval_platform.evaluation.domain import EvaluationCriteria
from ai_eval_platform.storage.models import DatasetVersion, utc_now
from ai_eval_platform.storage.repositories import (
    DatasetVersionRepository,
    EvaluationCaseRepository,
)

from .status import (
    DRAFT,
    FINALIZED,
    LIFECYCLE_METADATA_KEY,
    DatasetAlreadyFinalizedError,
    DatasetLifecycleError,
    DatasetNotFinalizedError,
    DatasetValidationError,
    lifecycle_status,
)

HASH_FORMAT = "ai-eval-dataset-cases-v1"


@dataclass(frozen=True)
class DatasetFinalization:
    dataset_version_id: str
    case_count: int
    content_hash: str


def _case_payload(case: Any) -> dict[str, Any]:
    metadata = getattr(case, "metadata_json", None)

    if metadata is None:
        metadata = {}
    elif not isinstance(metadata, dict):
        raise DatasetValidationError(
            f"Case '{getattr(case, 'case_id', '<unknown>')}' metadata must be "
            "a mapping."
        )

    return {
        "external_case_id": getattr(case, "external_case_id", None),
        "question": getattr(case, "question", None),
        "expected_answer": getattr(case, "expected_answer", None),
        "task_type": getattr(case, "task_type", None),
        "difficulty": getattr(case, "difficulty", None),
        "metadata": metadata,
    }


def _canonical_case(case: Any) -> str:
    try:
        return json.dumps(
            _case_payload(case),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise DatasetValidationError(
            f"Case '{getattr(case, 'case_id', '<unknown>')}' cannot be "
            f"serialized canonically: {exc}"
        ) from exc


def compute_content_hash(cases: Iterable[Any]) -> str:
    """SHA-256 over canonical case content, independent of row order.

    Database-generated identifiers, timestamps and lifecycle metadata are
    excluded. Case content, expected output and the case metadata (including
    the reserved evaluation criteria) are included.
    """
    canonical_cases = sorted(_canonical_case(case) for case in cases)
    payload = json.dumps(
        {"format": HASH_FORMAT, "cases": canonical_cases},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_case(case: Any) -> None:
    case_id = getattr(case, "case_id", "<unknown>")
    question = getattr(case, "question", None)

    if not isinstance(question, str) or not question.strip():
        raise DatasetValidationError(
            f"Case '{case_id}' has no usable question."
        )

    for field in (
        "external_case_id",
        "expected_answer",
        "task_type",
        "difficulty",
    ):
        value = getattr(case, field, None)

        if value is not None and not isinstance(value, str):
            raise DatasetValidationError(
                f"Case '{case_id}' field '{field}' must be text or null."
            )

    external_id = getattr(case, "external_case_id", None)

    if external_id is not None and not external_id.strip():
        raise DatasetValidationError(
            f"Case '{case_id}' has a blank external case identifier."
        )

    metadata = getattr(case, "metadata_json", None)

    if metadata is not None and not isinstance(metadata, dict):
        raise DatasetValidationError(
            f"Case '{case_id}' metadata must be a mapping."
        )

    try:
        EvaluationCriteria.from_case_metadata(metadata or {})
    except ValueError as exc:
        raise DatasetValidationError(
            f"Case '{case_id}' has invalid evaluation criteria: {exc}"
        ) from exc

    try:
        parse_case_classification(metadata or {})
    except CaseClassificationError as exc:
        raise DatasetValidationError(
            f"Case '{case_id}' has an invalid case classification: {exc}"
        ) from exc


def validate_cases_for_finalization(cases: Iterable[Any]) -> list[Any]:
    rows = list(cases)

    if not rows:
        raise DatasetValidationError(
            "A dataset version needs at least one case before it can be "
            "finalized."
        )

    identifiers: set[str] = set()

    for case in rows:
        _validate_case(case)
        external_id = getattr(case, "external_case_id", None)

        if external_id is None:
            continue

        if external_id in identifiers:
            raise DatasetValidationError(
                "Case identifiers must be unique within a dataset version; "
                f"'{external_id}' appears more than once."
            )

        identifiers.add(external_id)

    return rows


def finalize_dataset_version(
    session: Session,
    dataset_version_id: str,
    *,
    now: Callable[[], datetime] | None = None,
) -> DatasetVersion:
    """Validate and finalize one version inside the caller's transaction.

    Nothing is written until every check has passed. The lifecycle marker,
    the persisted case count and the content hash are assigned together and
    flushed once, so a failure leaves the version in DRAFT.
    """
    version = DatasetVersionRepository(session).get_required(dataset_version_id)

    if lifecycle_status(version) == FINALIZED:
        raise DatasetAlreadyFinalizedError(
            f"Dataset version '{dataset_version_id}' is already finalized; "
            "create a new version instead."
        )

    session.flush()
    cases = validate_cases_for_finalization(
        EvaluationCaseRepository(session).list_for_dataset(dataset_version_id)
    )
    digest = compute_content_hash(cases)

    metadata = dict(version.metadata_json or {})
    metadata[LIFECYCLE_METADATA_KEY] = FINALIZED
    metadata["finalized_at"] = (now() if now is not None else utc_now()).isoformat()

    version.metadata_json = metadata
    version.case_count = len(cases)
    version.content_hash = digest
    session.flush()

    return version


def verify_finalized(
    session: Session,
    dataset_version_id: str,
) -> DatasetVersion:
    """Require a finalized version whose persisted content matches its hash."""
    version = DatasetVersionRepository(session).get_required(dataset_version_id)

    if lifecycle_status(version) != FINALIZED:
        raise DatasetNotFinalizedError(
            f"Dataset version '{dataset_version_id}' is in "
            f"{lifecycle_status(version)!r} state; it must be finalized before "
            "it can be evaluated or used for release coverage."
        )

    cases = EvaluationCaseRepository(session).list_for_dataset(dataset_version_id)

    if not cases:
        raise DatasetValidationError(
            f"Finalized dataset version '{dataset_version_id}' contains no "
            "cases."
        )

    if not version.content_hash:
        raise DatasetValidationError(
            f"Finalized dataset version '{dataset_version_id}' has no content "
            "hash."
        )

    expected = compute_content_hash(cases)

    if version.content_hash != expected:
        raise DatasetValidationError(
            f"Dataset version '{dataset_version_id}' content does not match "
            "its content hash; the finalized dataset was modified."
        )

    return version


class DatasetLifecycleService:
    """Session-per-operation facade for dataset finalization."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], AbstractContextManager[Session]],
    ) -> None:
        self._session_factory = session_factory

    def finalize(self, dataset_version_id: str) -> DatasetFinalization:
        with self._session_factory() as session:
            version = finalize_dataset_version(session, dataset_version_id)
            return DatasetFinalization(
                dataset_version_id=str(version.dataset_version_id),
                case_count=int(version.case_count),
                content_hash=str(version.content_hash),
            )


__all__ = [
    "DRAFT",
    "FINALIZED",
    "DatasetAlreadyFinalizedError",
    "DatasetFinalization",
    "DatasetLifecycleError",
    "DatasetLifecycleService",
    "DatasetNotFinalizedError",
    "DatasetValidationError",
    "compute_content_hash",
    "finalize_dataset_version",
    "validate_cases_for_finalization",
    "verify_finalized",
]
