
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from .non_empty_string import NonEmptyString


class EvidenceRef(BaseModel):
   

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    evidence_id: NonEmptyString
    evidence_type: NonEmptyString
    artifact_ref: NonEmptyString
    subject_version_id: NonEmptyString

    content_hash: NonEmptyString | None = None
    run_id: NonEmptyString | None = None
    #eza evidence kent 8aalat w tsa7a7it
    corrects_evidence_id: NonEmptyString | None = None

    @classmethod
    def validate_correction_reference(
        cls,
        evidence: EvidenceRef,
    ) -> None:
      
        if evidence.corrects_evidence_id == evidence.evidence_id:
            raise ValueError(
                "Evidence cannot correct itself."
            )
