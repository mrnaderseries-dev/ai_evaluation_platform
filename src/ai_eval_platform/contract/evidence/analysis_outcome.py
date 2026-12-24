from __future__ import annotations

from enum import StrEnum


class AnalysisOutcome(StrEnum):
    """Possible outcomes of an analysis component evaluation."""

    FINDINGS_FOUND = "findings_found"
    NO_FINDINGS = "no_findings"
    NOT_APPLICABLE = "not_applicable"
    ERROR = "error"