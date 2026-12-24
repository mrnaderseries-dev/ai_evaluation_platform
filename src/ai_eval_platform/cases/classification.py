"""Static risk and verifiability labels that a dataset author writes per case.

The labels live in the reserved ``case_classification`` object of
``EvaluationCase.metadata_json`` and are therefore part of the dataset content
hash. They are parsed strictly and only from that static metadata: this module
never receives evaluator output, and evaluators never receive its values. See
``docs/datasets/case_classification.md``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

CASE_CLASSIFICATION_METADATA_KEY = "case_classification"


class Risk(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ReviewRequirement(StrEnum):
    NONE = "NONE"
    GENERAL = "GENERAL"
    EXPERT = "EXPERT"


_FIELDS = ("risk", "reference_available", "derivable", "review_requirement")


class CaseClassificationError(ValueError):
    """A ``case_classification`` object is present but not valid."""


@dataclass(frozen=True)
class CaseClassification:
    risk: Risk
    reference_available: bool
    derivable: bool
    review_requirement: ReviewRequirement

    @property
    def effective_review_requirement(self) -> ReviewRequirement:
        if self.risk is Risk.HIGH and self.review_requirement is ReviewRequirement.NONE:
            return ReviewRequirement.GENERAL
        return self.review_requirement

    @property
    def review_required(self) -> bool:
        return self.effective_review_requirement is not ReviewRequirement.NONE

    @property
    def verification_possible(self) -> bool:
        return self.reference_available or self.derivable


def _enum_field(payload: Mapping[str, Any], name: str, vocabulary: type[StrEnum]) -> Any:
    value = payload[name]
    allowed = ", ".join(item.value for item in vocabulary)

    if type(value) is not str:
        raise CaseClassificationError(
            f"{CASE_CLASSIFICATION_METADATA_KEY}.{name} must be one of {allowed}; "
            f"got a value of type {type(value).__name__}."
        )

    try:
        return vocabulary(value)
    except ValueError:
        raise CaseClassificationError(
            f"{CASE_CLASSIFICATION_METADATA_KEY}.{name} must be exactly one of {allowed}."
        ) from None


def _boolean_field(payload: Mapping[str, Any], name: str) -> bool:
    value = payload[name]

    if type(value) is not bool:
        raise CaseClassificationError(
            f"{CASE_CLASSIFICATION_METADATA_KEY}.{name} must be a JSON boolean; "
            f"got a value of type {type(value).__name__}."
        )

    return value


def parse_case_classification(metadata: Mapping[str, Any] | None) -> CaseClassification | None:
    """The case's static classification, or ``None`` when the case is unclassified.

    Only an absent key means unclassified. A present key must hold an object
    with exactly the four fields and their fixed vocabularies; anything else,
    including ``null`` and partial objects, is rejected rather than degraded.
    """
    if metadata is None:
        return None

    if not isinstance(metadata, Mapping):
        raise CaseClassificationError(
            f"evaluation case metadata must be a mapping to carry {CASE_CLASSIFICATION_METADATA_KEY}."
        )

    if CASE_CLASSIFICATION_METADATA_KEY not in metadata:
        return None

    payload = metadata[CASE_CLASSIFICATION_METADATA_KEY]

    if not isinstance(payload, Mapping):
        raise CaseClassificationError(
            f"{CASE_CLASSIFICATION_METADATA_KEY} must be an object; got a value of type {type(payload).__name__}."
        )

    unknown = sorted(str(key) for key in payload if key not in _FIELDS)
    if unknown:
        raise CaseClassificationError(
            f"{CASE_CLASSIFICATION_METADATA_KEY} has unknown fields: {', '.join(unknown)}. "
            f"Required fields: {', '.join(_FIELDS)}."
        )

    missing = [name for name in _FIELDS if name not in payload]
    if missing:
        raise CaseClassificationError(
            f"{CASE_CLASSIFICATION_METADATA_KEY} is missing required fields: {', '.join(missing)}."
        )

    return CaseClassification(
        risk=_enum_field(payload, "risk", Risk),
        reference_available=_boolean_field(payload, "reference_available"),
        derivable=_boolean_field(payload, "derivable"),
        review_requirement=_enum_field(payload, "review_requirement", ReviewRequirement),
    )


__all__ = [
    "CASE_CLASSIFICATION_METADATA_KEY",
    "CaseClassification",
    "CaseClassificationError",
    "ReviewRequirement",
    "Risk",
    "parse_case_classification",
]
