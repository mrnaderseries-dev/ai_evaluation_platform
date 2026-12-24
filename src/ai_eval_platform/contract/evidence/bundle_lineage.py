from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


NonEmptyString = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
]


class LineageRelation(StrEnum):
    SUPERSEDES = "supersedes" #hal eja evidence jadid..w hayda version el 2a7dath
    CORRECTS = "corrects"#ken fih shi 8alat w tsala7


class BundleLineage(BaseModel):
    #byebne 3alaka ma ben bundel law fih ...by7aded kif tkoun contract 3alaka

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    lineage_id: UUID = Field(default_factory=uuid4)

    source_bundle_id: UUID#jadida
    target_bundle_id: UUID#aslya

    relation: LineageRelation

    reason: NonEmptyString

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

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
    def validate_lineage(self) -> BundleLineage:
        if self.source_bundle_id == self.target_bundle_id:
            raise ValueError(
                "A bundle cannot have a lineage relationship with itself."
            )

        return self