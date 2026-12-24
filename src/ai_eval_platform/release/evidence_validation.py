from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ai_eval_platform.release.domain import EvidenceReference


_FROZEN_CONFIG = ConfigDict(frozen=True, extra="forbid")


class EvidenceFinding(BaseModel):
    """A single evidence validation finding."""

    model_config = _FROZEN_CONFIG

    code: str = Field(min_length=1)
    severity: str = Field(min_length=1)
    message: str = Field(min_length=1)


class ValidatedEvidenceReport(BaseModel):
    """The result of validating evidence scope for a release execution."""

    model_config = _FROZEN_CONFIG

    findings: tuple[EvidenceFinding, ...] = ()
    evidence_validation_status: str = Field(min_length=1)
    completeness_status: str = Field(min_length=1)


def validate_evidence_scope(
    *,
    plan: Any,
    execution_id: str,
    runs: list[dict[str, Any]],
) -> ValidatedEvidenceReport:
    """Validate that required evidence exists for both plan versions."""

    baseline_version_id = plan.from_agent_version_id
    candidate_version_id = plan.to_agent_version_id

    runs_by_version: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        version_id = run.get("agent_version_id")
        if version_id is not None:
            runs_by_version.setdefault(version_id, []).append(run)

    findings: list[EvidenceFinding] = []

    baseline_runs = runs_by_version.get(baseline_version_id, [])
    if not baseline_runs:
        findings.append(
            EvidenceFinding(
                code="missing_baseline_evidence",
                severity="error",
                message=(
                    f"No completed baseline evidence for version '{baseline_version_id}' "
                    f"in execution '{execution_id}'."
                ),
        ))

    candidate_runs = runs_by_version.get(candidate_version_id, [])
    if not candidate_runs:
        findings.append(
            EvidenceFinding(
                code="missing_candidate_evidence",
                severity="error",
                message=(
                    f"No completed candidate evidence for version '{candidate_version_id}' "
                    f"in execution '{execution_id}'."
                ),
        ))

    if findings:
        evidence_validation_status = "invalid"
        completeness_status = "incomplete"
    else:
        evidence_validation_status = "valid"
        completeness_status = "complete"

    return ValidatedEvidenceReport(
        findings=tuple(findings),
        evidence_validation_status=evidence_validation_status,
        completeness_status=completeness_status,
    )


__all__ = [
    "EvidenceFinding",
    "ValidatedEvidenceReport",
    "validate_evidence_scope",
]
