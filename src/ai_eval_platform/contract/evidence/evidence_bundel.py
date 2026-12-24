
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .evidence_ref import EvidenceRef
from .non_empty_string import NonEmptyString

class EvidenceBundle(BaseModel):
  

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    bundle_id: UUID = Field(default_factory=uuid4)
    schema_version: Literal["1.0"] = "1.0"

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    system_id: NonEmptyString
    candidate_version_id: NonEmptyString
    evaluation_id: NonEmptyString

    baseline_version_id: NonEmptyString | None = None

    evidence_refs: tuple[EvidenceRef, ...] = Field(
        min_length=1
    )

    collection_id: NonEmptyString | None = None
    supersedes_bundle_id: UUID | None = None

    @field_validator("created_at")
    @classmethod
    def require_timezone_aware_timestamp(
        cls,
        value: datetime,
    ) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                "created_at must be timezone-aware."
            )
        return value

    @model_validator(mode="after")
    def validate_bundle_invariants(self) -> EvidenceBundle:
        if self.baseline_version_id == self.candidate_version_id:
            if self.baseline_version_id is not None:
                raise ValueError(
                    "Baseline and candidate versions must differ."
                )

        evidence_ids = [
            ref.evidence_id for ref in self.evidence_refs
        ]

        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError(
                "Evidence references must have unique evidence_id values."
            )

        if any(
            ref.subject_version_id != self.candidate_version_id
            for ref in self.evidence_refs
        ):
            raise ValueError(
                "All evidence references must match the candidate version."
            )

        return self