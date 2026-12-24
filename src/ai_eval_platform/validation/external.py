"""External human-labelled sets whose annotator details are not ours. See ``docs/evaluation/judge_validation_registry.md``.

Our annotation rules (two blind annotators with recorded resolutions, D2) cannot be checked for such a set, so it
yields measured rates and a PILOT or INCONCLUSIVE status, never VALIDATED.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .canonical import content_hash, has_surrogate, is_hex64
from .derivation import APPROVED_CONFIDENCE_LEVEL, RecordStatus, StudyKind
from .item_set import ItemSet, RiskAssignment, RiskLevel
from .judge_outcomes import AnswerLabel, ClaimLabel, IncompleteStudyError, answer_label
from .rates import FALSE_ACCEPT_LIMITS, FALSE_REJECT_LIMITS, RateStage, StratumRates, stratum_rates
from .strata import JudgeReceipt, StratumEvidence, StratumEvidenceError, stratum_evidence

EXTERNAL_SOURCE_SCHEMA_VERSION = "external-label-source/1"
EXTERNAL_LABELS_SCHEMA_VERSION = "external-labels/1"
UNVERIFIABLE_FINDING = "EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE"

_SOURCE_FIELDS = frozenset(
    {
        "schema_version",
        "name",
        "source_reference",
        "licence",
        "file_hashes",
        "labelling_statement",
        "annotation_rules_verifiable",
    }
)
_CLAIM_LABELS = frozenset(label.value for label in ClaimLabel)


class ExternalLabelError(ValueError):
    pass


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or has_surrogate(value):
        raise ExternalLabelError(f"{name} must be non-empty text without surrounding whitespace.")
    return value


@dataclass(frozen=True)
class ExternalLabelSource:
    name: str
    source_reference: str
    licence: str
    file_hashes: tuple[tuple[str, str], ...]
    labelling_statement: str

    def __post_init__(self) -> None:
        _text(self.name, "name")
        _text(self.source_reference, "source_reference")
        _text(self.licence, "licence")
        _text(self.labelling_statement, "labelling_statement")
        pairs = tuple(self.file_hashes)
        if not pairs:
            raise ExternalLabelError("file_hashes must name at least one source file and its SHA-256.")
        names = []
        for pair in pairs:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ExternalLabelError("file_hashes must be pairs of file name and SHA-256.")
            names.append(_text(pair[0], "file name"))
            if not is_hex64(pair[1]):
                raise ExternalLabelError("every file hash must be 64 lowercase hex characters.")
        if len(set(names)) != len(names):
            raise ExternalLabelError("a file name appears more than once in file_hashes.")
        object.__setattr__(self, "file_hashes", tuple(sorted(pairs)))

    @property
    def annotation_rules_verifiable(self) -> bool:
        return False

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": EXTERNAL_SOURCE_SCHEMA_VERSION,
            "name": self.name,
            "source_reference": self.source_reference,
            "licence": self.licence,
            "file_hashes": dict(self.file_hashes),
            "labelling_statement": self.labelling_statement,
            "annotation_rules_verifiable": False,
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.payload())


def external_source_from_payload(payload: object) -> ExternalLabelSource:
    if not isinstance(payload, Mapping) or set(payload) != _SOURCE_FIELDS:
        raise ExternalLabelError(f"the source description must have exactly the fields {', '.join(sorted(_SOURCE_FIELDS))}.")
    if payload["schema_version"] != EXTERNAL_SOURCE_SCHEMA_VERSION:
        raise ExternalLabelError(f"the source description schema_version must be {EXTERNAL_SOURCE_SCHEMA_VERSION}.")
    if payload["annotation_rules_verifiable"] is not False:
        raise ExternalLabelError("an external set's annotation rules are not verifiable; the field must be false.")
    hashes = payload["file_hashes"]
    if not isinstance(hashes, Mapping):
        raise ExternalLabelError("file_hashes must be an object of file name to SHA-256.")
    return ExternalLabelSource(
        name=payload["name"],
        source_reference=payload["source_reference"],
        licence=payload["licence"],
        file_hashes=tuple(hashes.items()),
        labelling_statement=payload["labelling_statement"],
    )


@dataclass(frozen=True)
class ExternalLabelSet:
    source: ExternalLabelSource
    item_set: ItemSet
    final_labels: tuple[tuple[tuple[str, str], str], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.source, ExternalLabelSource) or not isinstance(self.item_set, ItemSet):
            raise ExternalLabelError("an external label set needs an ExternalLabelSource and an ItemSet.")
        pairs = tuple(self.final_labels)
        keys = [key for key, _ in pairs]
        expected = {(entry.item_id, claim_id) for entry in self.item_set.items for claim_id in entry.claim_ids}
        if len(set(keys)) != len(keys) or set(keys) != expected:
            raise ExternalLabelError("the external labels must cover every claim of the item set exactly once.")
        if not all(isinstance(label, str) and label in _CLAIM_LABELS for _, label in pairs):
            raise ExternalLabelError(f"every final label must be one of {', '.join(sorted(_CLAIM_LABELS))}.")
        object.__setattr__(self, "final_labels", tuple(sorted(pairs)))

    @property
    def annotation_rules_verifiable(self) -> bool:
        return False

    @property
    def item_set_content_hash(self) -> str:
        return self.item_set.content_hash

    @property
    def answer_labels(self) -> tuple[tuple[str, AnswerLabel], ...]:
        finals: dict[str, list[str]] = {}
        for (item_id, _), label in self.final_labels:
            finals.setdefault(item_id, []).append(label)
        return tuple((item_id, answer_label(finals[item_id])) for item_id in sorted(finals))

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": EXTERNAL_LABELS_SCHEMA_VERSION,
            "source_content_hash": self.source.content_hash,
            "item_set_content_hash": self.item_set_content_hash,
            "claims": [
                {"item_id": item_id, "claim_id": claim_id, "final_label": label}
                for (item_id, claim_id), label in self.final_labels
            ],
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.payload())


def build_external_label_set(
    source: ExternalLabelSource, item_set: ItemSet, final_labels: Mapping[tuple[str, str], str]
) -> ExternalLabelSet:
    if not isinstance(final_labels, Mapping):
        raise ExternalLabelError("final_labels must map (item_id, claim_id) to a claim label.")
    return ExternalLabelSet(source, item_set, tuple(final_labels.items()))


@dataclass(frozen=True)
class ExternalEvidence:
    status: str
    findings: tuple[str, ...]
    stratum: StratumEvidence
    rates: StratumRates
    source_content_hash: str
    label_content_hash: str


def external_evidence(
    label_set: ExternalLabelSet,
    risk_assignment: RiskAssignment,
    receipts: Sequence[JudgeReceipt],
    risk_level: str,
    *,
    study_kind: str,
    confidence_level: float,
    false_accept_limits: Mapping[str, float],
    false_reject_limit: float,
) -> ExternalEvidence:
    if not isinstance(label_set, ExternalLabelSet):
        raise ExternalLabelError("label_set must be an ExternalLabelSet.")
    if study_kind not in StudyKind.__members__:
        raise ExternalLabelError(f"study_kind must be one of {', '.join(StudyKind)}.")
    if isinstance(confidence_level, bool) or confidence_level != APPROVED_CONFIDENCE_LEVEL:
        raise ExternalLabelError("confidence_level must be the approved 0.95.")
    if not isinstance(false_accept_limits, Mapping) or dict(false_accept_limits) != FALSE_ACCEPT_LIMITS:
        raise ExternalLabelError("false_accept_limits must be the approved limits.")
    level = RiskLevel(risk_level)
    if isinstance(false_reject_limit, bool) or false_reject_limit != FALSE_REJECT_LIMITS[level.value]:
        raise ExternalLabelError("false_reject_limit must be the approved limit.")
    try:
        stratum = stratum_evidence(
            label_set.item_set, risk_assignment, dict(label_set.answer_labels), receipts, level
        )
    except IncompleteStudyError:
        raise
    except (StratumEvidenceError, ValueError) as exc:
        raise ExternalLabelError(str(exc)) from None
    rates = stratum_rates(stratum.counts, level.value, confidence_level=confidence_level)
    if study_kind == StudyKind.PILOT.value:
        status = RecordStatus.PILOT_REJECTED if rates.stage is RateStage.BREACH else RecordStatus.PILOT_INCONCLUSIVE
    else:
        status = RecordStatus.INCONCLUSIVE
    return ExternalEvidence(
        status=status.value,
        findings=(UNVERIFIABLE_FINDING,),
        stratum=stratum,
        rates=rates,
        source_content_hash=label_set.source.content_hash,
        label_content_hash=label_set.content_hash,
    )


__all__ = [
    "EXTERNAL_LABELS_SCHEMA_VERSION",
    "EXTERNAL_SOURCE_SCHEMA_VERSION",
    "UNVERIFIABLE_FINDING",
    "ExternalEvidence",
    "ExternalLabelError",
    "ExternalLabelSet",
    "ExternalLabelSource",
    "build_external_label_set",
    "external_evidence",
    "external_source_from_payload",
]
