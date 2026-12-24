from __future__ import annotations

from typing import Any

LIFECYCLE_METADATA_KEY = "dataset_lifecycle"
DRAFT = "draft"
FINALIZED = "finalized"
LIFECYCLE_STATES = frozenset({DRAFT, FINALIZED})


class DatasetLifecycleError(Exception):
    """Base error for dataset lifecycle and immutability violations."""


class DatasetValidationError(DatasetLifecycleError):
    """Raised when a dataset cannot be finalized or verified."""


class DatasetNotFinalizedError(DatasetLifecycleError):
    """Raised when a consumer requires a finalized dataset version."""


class DatasetAlreadyFinalizedError(DatasetLifecycleError):
    """Raised when finalization is repeated."""


class DatasetImmutableError(DatasetLifecycleError):
    """Raised when a finalized dataset or case would be modified."""


def _metadata(version: Any) -> dict[str, Any]:
    raw = getattr(version, "metadata_json", None)
    return dict(raw) if isinstance(raw, dict) else {}


def lifecycle_status(version: Any) -> str:
    """Return the declared state, treating a missing marker as DRAFT.

    An unrecognised value is refused instead of guessed: silently reading a
    typo as draft or finalized would make the lifecycle authorization depend
    on spelling.
    """
    version_id = getattr(version, "dataset_version_id", "<unknown>")
    raw = _metadata(version).get(LIFECYCLE_METADATA_KEY, DRAFT)

    if not isinstance(raw, str) or raw not in LIFECYCLE_STATES:
        raise DatasetValidationError(
            f"Dataset version '{version_id}' has an unrecognised lifecycle "
            f"state {raw!r}; expected one of {sorted(LIFECYCLE_STATES)}."
        )

    return raw


def is_finalized(version: Any) -> bool:
    return lifecycle_status(version) == FINALIZED
