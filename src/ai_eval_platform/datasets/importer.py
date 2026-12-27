from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.metrics import unresolvable
from ai_eval_platform.evaluation.run_inputs import (
    DATA_CLASS_METADATA_KEY,
    MAX_DATA_CLASS_LENGTH,
)
from ai_eval_platform.planning.dataset_matcher import (
    INELIGIBLE_QUALITY_STATUSES,
    QUALITY_RANK,
)
from ai_eval_platform.storage.models import (
    Dataset,
    DatasetVersion,
    EvaluationCase,
    Tenant,
    new_id,
)
from ai_eval_platform.storage.repositories import (
    DatasetRepository,
    DatasetVersionRepository,
    EvaluationCaseRepository,
)

from .lifecycle import finalize_dataset_version, validate_cases_for_finalization
from .status import LIFECYCLE_METADATA_KEY, DatasetLifecycleError

QUALITY_STATUS_KEY = "quality_status"
METRICS_KEY = "metrics_covered"
DECLARED_BY_A_PERSON = (DATA_CLASS_METADATA_KEY, QUALITY_STATUS_KEY)
RESERVED_KEYS = (LIFECYCLE_METADATA_KEY, "finalized_at")
LIST_KEYS = (
    "capabilities_covered",
    "requirement_types_covered",
    METRICS_KEY,
    "agent_types_supported",
    "validation_evidence_refs",
    "limitations",
)
QUALITY_STATUSES = frozenset(QUALITY_RANK) | INELIGIBLE_QUALITY_STATUSES
DOCUMENT_KEYS = frozenset({"dataset", "metadata", "cases"})
TEXT_LENGTHS = {
    "external_case_id": 255,
    "question": None,
    "expected_answer": None,
    "task_type": 100,
    "difficulty": 50,
}
REQUIRED_TEXTS = ("external_case_id", "question")
CASE_KEYS = frozenset(TEXT_LENGTHS) | {"metadata"}
MAX_NAME_LENGTH = 255
MAX_VERSION_LENGTH = 100


class DatasetImportError(ValueError):
    pass


@dataclass(frozen=True)
class DatasetImport:
    name: str
    version: str
    metadata: Mapping[str, Any]
    cases: tuple[Mapping[str, Any], ...]


def _text(value: Any, label: str, limit: int | None, *, required: bool) -> None:
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip():
        raise DatasetImportError(f"{label} must be text that is not empty")
    if limit is not None and len(value) > limit:
        raise DatasetImportError(f"{label} is longer than {limit} characters")


def _keys(document: Any, allowed: frozenset[str], label: str) -> None:
    if not isinstance(document, Mapping):
        raise DatasetImportError(f"{label} must be a JSON object")

    unknown = sorted(set(document) - allowed)

    if unknown:
        raise DatasetImportError(f"{label} has unknown fields: {', '.join(unknown)}")


def _declared(metadata: Any, options: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(metadata, Mapping):
        raise DatasetImportError("metadata must be a JSON object")

    declared = dict(metadata)

    for key, value in options.items():
        if key in declared and declared[key] != value:
            raise DatasetImportError(f"the file and the option declare {key} differently")
        declared[key] = value

    for key in RESERVED_KEYS:
        if key in declared:
            raise DatasetImportError(f"metadata.{key} is written by the platform only")

    for key in DECLARED_BY_A_PERSON:
        if key not in declared:
            raise DatasetImportError(
                f"{key} is declared neither in the file nor as an option"
            )

    _text(
        declared[DATA_CLASS_METADATA_KEY],
        f"metadata.{DATA_CLASS_METADATA_KEY}",
        MAX_DATA_CLASS_LENGTH,
        required=True,
    )
    quality = declared[QUALITY_STATUS_KEY]

    if not isinstance(quality, str) or quality.strip().lower() not in QUALITY_STATUSES:
        raise DatasetImportError(
            f"metadata.{QUALITY_STATUS_KEY} must be one of "
            + ", ".join(sorted(QUALITY_STATUSES))
        )

    if not isinstance(declared.get("is_active", True), bool):
        raise DatasetImportError("metadata.is_active must be true or false")

    for key in LIST_KEYS:
        value = declared.get(key, [])
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise DatasetImportError(f"metadata.{key} must be a list of texts")

    unknown = unresolvable(item.strip() for item in declared.get(METRICS_KEY, []))

    if unknown:
        raise DatasetImportError(
            f"metadata.{METRICS_KEY} names metrics that no evaluator produces: "
            + ", ".join(unknown)
        )
    return declared


def _case(document: Any, index: int) -> dict[str, Any]:
    label = f"cases[{index}]"
    _keys(document, CASE_KEYS, label)

    for name, limit in TEXT_LENGTHS.items():
        _text(document.get(name), f"{label}.{name}", limit, required=name in REQUIRED_TEXTS)

    if not isinstance(document.get("metadata", {}), Mapping):
        raise DatasetImportError(f"{label}.metadata must be a JSON object")

    return {
        **{name: document.get(name) for name in TEXT_LENGTHS},
        "metadata_json": dict(document.get("metadata", {})),
    }


def parse_dataset_import(
    document: Mapping[str, Any], *, version: str, options: Mapping[str, Any]
) -> DatasetImport:
    _keys(document, DOCUMENT_KEYS, "the file")
    missing = sorted(DOCUMENT_KEYS - set(document))

    if missing:
        raise DatasetImportError(f"the file lacks {', '.join(missing)}")

    _text(document["dataset"], "dataset", MAX_NAME_LENGTH, required=True)
    _text(version, "the version", MAX_VERSION_LENGTH, required=True)
    metadata = _declared(document["metadata"], options)

    if not isinstance(document["cases"], list):
        raise DatasetImportError("cases must be a list")

    cases = tuple(_case(item, index) for index, item in enumerate(document["cases"]))

    try:
        validate_cases_for_finalization(
            SimpleNamespace(case_id=case["external_case_id"], **case) for case in cases
        )
    except DatasetLifecycleError as error:
        raise DatasetImportError(str(error)) from None

    return DatasetImport(document["dataset"], version, metadata, cases)


def store_dataset_import(
    session: Session, tenant_id: str, item: DatasetImport
) -> DatasetVersion:
    tenant = session.get(Tenant, tenant_id)

    if tenant is None:
        raise DatasetImportError("the tenant does not exist")
    if tenant.status != "active":
        raise DatasetImportError("the tenant is not active")

    datasets = DatasetRepository(session)
    versions = DatasetVersionRepository(session)
    dataset = datasets.get_by_name(item.name)

    if dataset is not None and dataset.tenant_id != tenant_id:
        raise DatasetImportError("the dataset name is not available")

    try:
        if dataset is None:
            dataset = datasets.create(
                Dataset(dataset_id=new_id(), name=item.name, tenant_id=tenant_id)
            )
        elif versions.get_by_version(dataset.dataset_id, item.version) is not None:
            raise DatasetImportError(
                "the dataset already has this version; it is never overwritten"
            )

        row = versions.create(
            DatasetVersion(
                dataset_version_id=new_id(),
                dataset_id=dataset.dataset_id,
                version=item.version,
                case_count=len(item.cases),
                tenant_id=tenant_id,
                metadata_json=dict(item.metadata),
            )
        )
        EvaluationCaseRepository(session).create_many(
            [
                EvaluationCase(
                    case_id=new_id(),
                    dataset_version_id=row.dataset_version_id,
                    tenant_id=tenant_id,
                    **case,
                )
                for case in item.cases
            ]
        )
    except IntegrityError:
        raise DatasetImportError(
            "the dataset or this version was created at the same time; nothing was written"
        ) from None

    return finalize_dataset_version(session, row.dataset_version_id)


__all__ = [
    "DatasetImport",
    "DatasetImportError",
    "parse_dataset_import",
    "store_dataset_import",
]
