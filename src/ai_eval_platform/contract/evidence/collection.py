
from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .analysis_outcome import AnalysisOutcome
from .component_status import ComponentStatus
from .non_empty_string import NonEmptyString


class CollectionStatus(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    FAILED = "failed"


class AnalysisComponentResult(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    result_id: UUID = Field(default_factory=uuid4)
    component_name: NonEmptyString
    evaluation_id: NonEmptyString
    subject_version_id: NonEmptyString
    status: ComponentStatus
    outcome: AnalysisOutcome | None = None
    evidence_ids: tuple[UUID, ...] = ()
    completed_at: datetime | None = None

    @field_validator("completed_at")
    @classmethod
    def require_timezone_aware_completed_at(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and (
            value.tzinfo is None or value.utcoffset() is None
        ):
            raise ValueError("completed_at must be timezone-aware.")
        return value

    @model_validator(mode="after")
    def validate_result(self) -> AnalysisComponentResult:
        if self.status == ComponentStatus.COMPLETED:
            if self.outcome is None:
                raise ValueError(
                    "A completed component must declare an outcome."
                )
            if self.outcome == AnalysisOutcome.ERROR:
                raise ValueError(
                    "A completed component cannot have an error outcome."
                )
            if self.completed_at is None:
                raise ValueError(
                    "A completed component must declare completed_at."
                )
        else:
            if self.outcome is not None:
                raise ValueError(
                    "Only a completed component may declare an outcome."
                )
            if self.completed_at is not None:
                raise ValueError(
                    "completed_at is only valid for a completed component."
                )

        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("evidence_ids must not contain duplicates.")

        return self


class Collection(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    collection_id: UUID = Field(default_factory=uuid4)
    system_id: NonEmptyString

    evidence_profile_id: NonEmptyString
    evidence_profile_version: NonEmptyString

    status: CollectionStatus = CollectionStatus.OPEN

    required_components: tuple[NonEmptyString, ...]
    component_results: tuple[AnalysisComponentResult, ...] = ()
    evidence_ids: tuple[UUID, ...] = ()

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    @field_validator("created_at", "updated_at")
    @classmethod
    def require_timezone_aware_timestamp(
        cls, value: datetime
    ) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timestamp must be timezone-aware.")
        return value

    @model_validator(mode="after")
    def validate_collection(self) -> Collection:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot be earlier than created_at.")

        if len(self.required_components) != len(
            set(self.required_components)
        ):
            raise ValueError("required_components must not contain duplicates.")

        result_ids = [result.result_id for result in self.component_results]
        if len(result_ids) != len(set(result_ids)):
            raise ValueError("Component result IDs must be unique.")

        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("evidence_ids must not contain duplicates.")

        result_evidence_ids = {
            evidence_id
            for result in self.component_results
            for evidence_id in result.evidence_ids
        }
        if not result_evidence_ids.issubset(set(self.evidence_ids)):
            raise ValueError(
                "Collection must include evidence IDs referenced "
                "by component results."
            )

        return self

    def pending_required_components_for(
        self,
        evaluation_id: str,
        subject_version_id: str,
    ) -> tuple[NonEmptyString, ...]:
        target_results = [
            result
            for result in self.component_results
            if result.evaluation_id == evaluation_id
            and result.subject_version_id == subject_version_id
        ]

        completed_names = {
            result.component_name
            for result in target_results
            if result.status == ComponentStatus.COMPLETED
        }

        return tuple(
            name
            for name in self.required_components
            if name not in completed_names
        )

    def failed_required_components_for(
        self,
        evaluation_id: str,
        subject_version_id: str,
    ) -> tuple[NonEmptyString, ...]:
        target_results = [
            result
            for result in self.component_results
            if result.evaluation_id == evaluation_id
            and result.subject_version_id == subject_version_id
        ]

        results_by_name: dict[str, AnalysisComponentResult] = {}

        for result in target_results:
            if result.component_name in results_by_name:
                raise ValueError(
                    f"Duplicate component name {result.component_name!r}"
                )
            results_by_name[result.component_name] = result

        return tuple(
            name
            for name in self.required_components
            if name in results_by_name
            and results_by_name[name].status == ComponentStatus.FAILED
        )
