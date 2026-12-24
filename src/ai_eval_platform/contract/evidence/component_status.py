from __future__ import annotations

from enum import StrEnum


class ComponentStatus(StrEnum):
    """Status of an analysis component.

    COMPLETED and FAILED are evidence-specific terminal states.
    The release system uses different status values (SUCCEEDED, SUCCEEDED_NO_FINDINGS, etc.).
    """

    COMPLETED = "completed"
    FAILED = "failed"