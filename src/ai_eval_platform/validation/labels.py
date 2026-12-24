"""Claim-level human label set, agreement and answer roll-up (plan sections 3.2, 5.3, 7.1; D2, E5, F1)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from itertools import combinations
from typing import Any

from .canonical import content_hash, has_surrogate
from .item_set import ItemSet
from .judge_outcomes import AnswerLabel, ClaimLabel, answer_label

LABEL_SET_SCHEMA_VERSION = "validation-labels/1"
LABEL_ORIGIN_HUMAN = "human"
MIN_ANNOTATORS = 2

_CLAIM_LABELS = frozenset(label.value for label in ClaimLabel)
_PAYLOAD_FIELDS = frozenset(
    {
        "schema_version",
        "item_set_content_hash",
        "label_origin",
        "annotation_isolation_attested",
        "annotators",
        "annotator_count",
        "claims",
        "answers",
        "disagreement_count",
        "percent_agreement",
        "cohen_kappa",
        "cohen_kappa_status",
    }
)
_CLAIM_FIELDS = frozenset(
    {"item_id", "claim_id", "annotator_labels", "final_label", "disagreement", "resolution_method", "resolution_ref"}
)
_ANSWER_FIELDS = frozenset({"item_id", "answer_label"})


class LabelSetError(ValueError):
    pass


class ResolutionMethod(StrEnum):
    NOT_NEEDED = "NOT_NEEDED"
    DISCUSSION = "DISCUSSION"
    ADJUDICATION = "ADJUDICATION"


class KappaStatus(StrEnum):
    DEFINED = "DEFINED"
    UNDEFINED_EXPECTED_AGREEMENT_ONE = "UNDEFINED_EXPECTED_AGREEMENT_ONE"


@dataclass(frozen=True)
class ClaimAnnotation:
    item_id: str
    claim_id: str
    annotator_labels: tuple[tuple[str, str], ...]
    final_label: str
    resolution_method: ResolutionMethod
    resolution_ref: str | None

    def __post_init__(self) -> None:
        raw = self.annotator_labels
        if isinstance(raw, Mapping):
            raw = tuple(raw.items())
        if not isinstance(raw, tuple) or not all(isinstance(pair, tuple) and len(pair) == 2 for pair in raw):
            raise LabelSetError("annotator_labels must map each annotator to a label.")
        object.__setattr__(self, "annotator_labels", tuple(sorted(raw)))

    @property
    def labels(self) -> dict[str, str]:
        return dict(self.annotator_labels)

    @property
    def disagreement(self) -> bool:
        return len(set(self.labels.values())) > 1


@dataclass(frozen=True)
class Agreement:
    percent_agreement: float
    cohen_kappa: float | None
    cohen_kappa_status: KappaStatus


def _pair_kappa(first: Sequence[str], second: Sequence[str]) -> Fraction | None:
    n = len(first)
    observed = Fraction(sum(1 for a, b in zip(first, second) if a == b), n)
    expected = sum(
        (Fraction(first.count(label), n) * Fraction(second.count(label), n) for label in set(first) | set(second)),
        Fraction(0),
    )
    if expected == 1:
        return None
    return (observed - expected) / (1 - expected)


def agreement(annotators: Sequence[str], annotations: Sequence[ClaimAnnotation]) -> Agreement:
    names = list(annotators)
    rows = [annotation.labels for annotation in annotations]
    if len(names) < MIN_ANNOTATORS or not rows:
        raise LabelSetError(f"agreement needs at least {MIN_ANNOTATORS} annotators and one claim.")
    percent = Fraction(sum(1 for row in rows if len(set(row.values())) == 1), len(rows))
    kappas = []
    for first, second in combinations(sorted(names), 2):
        kappa = _pair_kappa([row[first] for row in rows], [row[second] for row in rows])
        if kappa is None:
            return Agreement(float(percent), None, KappaStatus.UNDEFINED_EXPECTED_AGREEMENT_ONE)
        kappas.append(kappa)
    return Agreement(float(percent), float(sum(kappas, Fraction(0)) / len(kappas)), KappaStatus.DEFINED)


def _identifier(value: object, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or has_surrogate(value):
        raise LabelSetError(f"{name} must be a non-empty string without surrounding whitespace.")
    return value


def _check_annotation(annotation: ClaimAnnotation, annotators: frozenset[str]) -> None:
    where = f"claim {annotation.item_id}/{annotation.claim_id}"
    labels = annotation.labels
    if set(labels) != annotators or len(annotation.annotator_labels) != len(annotators):
        raise LabelSetError(f"{where} must carry one label from each of the annotators and no other.")
    if not all(isinstance(label, str) and label in _CLAIM_LABELS for label in labels.values()):
        raise LabelSetError(f"{where}: an annotator label is outside {', '.join(sorted(_CLAIM_LABELS))}.")
    if not isinstance(annotation.final_label, str) or annotation.final_label not in _CLAIM_LABELS:
        raise LabelSetError(f"{where}: the final label is outside {', '.join(sorted(_CLAIM_LABELS))}.")
    if not isinstance(annotation.resolution_method, ResolutionMethod):
        raise LabelSetError(f"{where}: resolution_method must be a ResolutionMethod.")
    if annotation.disagreement:
        if annotation.resolution_method is ResolutionMethod.NOT_NEEDED:
            raise LabelSetError(f"{where} is a disagreement and needs a recorded human resolution.")
        reference = annotation.resolution_ref
        if not isinstance(reference, str) or not reference.strip() or has_surrogate(reference):
            raise LabelSetError(f"{where} is a disagreement and needs a resolution reference.")
        return
    if annotation.resolution_method is not ResolutionMethod.NOT_NEEDED or annotation.resolution_ref is not None:
        raise LabelSetError(f"{where} has no disagreement, so its resolution must be NOT_NEEDED without a reference.")
    if annotation.final_label != next(iter(labels.values())):
        raise LabelSetError(f"{where}: the final label must equal the agreed label.")


@dataclass(frozen=True)
class LabelSet:
    item_set: ItemSet
    annotators: tuple[str, ...]
    annotations: tuple[ClaimAnnotation, ...]
    label_origin: str
    annotation_isolation_attested: bool

    def __post_init__(self) -> None:
        if not isinstance(self.item_set, ItemSet):
            raise LabelSetError("item_set must be an ItemSet.")
        if self.label_origin != LABEL_ORIGIN_HUMAN:
            raise LabelSetError("label_origin must be human; model, judge or generator labels are refused.")
        if self.annotation_isolation_attested is not True:
            raise LabelSetError("annotation isolation must be attested: annotators blind to the judge and each other.")
        names = tuple(_identifier(name, "annotator id") for name in self.annotators)
        if len(set(names)) != len(names) or len(names) < MIN_ANNOTATORS:
            raise LabelSetError(f"a label set needs at least {MIN_ANNOTATORS} annotators with distinct ids.")
        object.__setattr__(self, "annotators", tuple(sorted(names)))

        expected = {(entry.item_id, claim_id) for entry in self.item_set.items for claim_id in entry.claim_ids}
        seen: set[tuple[str, str]] = set()
        annotations = tuple(self.annotations)
        allowed = frozenset(names)
        for annotation in annotations:
            if not isinstance(annotation, ClaimAnnotation):
                raise LabelSetError("every annotation must be a ClaimAnnotation.")
            key = (annotation.item_id, annotation.claim_id)
            if key not in expected:
                raise LabelSetError(f"claim {key[0]}/{key[1]} is not in the item set.")
            if key in seen:
                raise LabelSetError(f"claim {key[0]}/{key[1]} is labelled more than once.")
            seen.add(key)
            _check_annotation(annotation, allowed)
        if seen != expected:
            raise LabelSetError(f"{len(expected - seen)} claims of the item set are missing a label.")
        object.__setattr__(
            self, "annotations", tuple(sorted(annotations, key=lambda entry: (entry.item_id, entry.claim_id)))
        )

    @property
    def item_set_content_hash(self) -> str:
        return self.item_set.content_hash

    @property
    def annotator_count(self) -> int:
        return len(self.annotators)

    @property
    def disagreement_count(self) -> int:
        return sum(1 for annotation in self.annotations if annotation.disagreement)

    @property
    def agreement(self) -> Agreement:
        return agreement(self.annotators, self.annotations)

    @property
    def answer_labels(self) -> tuple[tuple[str, AnswerLabel], ...]:
        finals: dict[str, list[str]] = {}
        for annotation in self.annotations:
            finals.setdefault(annotation.item_id, []).append(annotation.final_label)
        return tuple((item_id, answer_label(finals[item_id])) for item_id in sorted(finals))

    def _count(self, label: AnswerLabel) -> int:
        return sum(1 for _, value in self.answer_labels if value is label)

    @property
    def good_count(self) -> int:
        return self._count(AnswerLabel.GOOD)

    @property
    def bad_count(self) -> int:
        return self._count(AnswerLabel.BAD)

    @property
    def excluded_unclear_count(self) -> int:
        return self._count(AnswerLabel.EXCLUDED_UNCLEAR)

    def payload(self) -> dict[str, Any]:
        result = self.agreement
        return {
            "schema_version": LABEL_SET_SCHEMA_VERSION,
            "item_set_content_hash": self.item_set_content_hash,
            "label_origin": self.label_origin,
            "annotation_isolation_attested": self.annotation_isolation_attested,
            "annotators": list(self.annotators),
            "annotator_count": self.annotator_count,
            "claims": [
                {
                    "item_id": annotation.item_id,
                    "claim_id": annotation.claim_id,
                    "annotator_labels": annotation.labels,
                    "final_label": annotation.final_label,
                    "disagreement": annotation.disagreement,
                    "resolution_method": annotation.resolution_method.value,
                    "resolution_ref": annotation.resolution_ref,
                }
                for annotation in self.annotations
            ],
            "answers": [{"item_id": item_id, "answer_label": label.value} for item_id, label in self.answer_labels],
            "disagreement_count": self.disagreement_count,
            "percent_agreement": result.percent_agreement,
            "cohen_kappa": result.cohen_kappa,
            "cohen_kappa_status": result.cohen_kappa_status.value,
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.payload())


def build_label_set(
    item_set: ItemSet,
    annotations: Sequence[ClaimAnnotation],
    *,
    annotators: Sequence[str],
    label_origin: str,
    annotation_isolation_attested: bool,
) -> LabelSet:
    return LabelSet(item_set, tuple(annotators), tuple(annotations), label_origin, annotation_isolation_attested)


def _exact(record: object, fields: frozenset[str], where: str) -> Mapping:
    if not isinstance(record, Mapping) or set(record) != fields:
        raise LabelSetError(f"{where} must have exactly the fields {', '.join(sorted(fields))}.")
    return record


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def label_set_from_payload(item_set: ItemSet, payload: object) -> LabelSet:
    record = _exact(payload, _PAYLOAD_FIELDS, "the label set")
    if record["schema_version"] != LABEL_SET_SCHEMA_VERSION:
        raise LabelSetError(f"the label set schema_version must be {LABEL_SET_SCHEMA_VERSION}.")
    if record["item_set_content_hash"] != item_set.content_hash:
        raise LabelSetError("the label set belongs to another item set.")
    if record["label_origin"] != LABEL_ORIGIN_HUMAN:
        raise LabelSetError("label_origin must be human; model, judge or generator labels are refused.")
    if record["annotation_isolation_attested"] is not True:
        raise LabelSetError("annotation isolation must be attested as true.")
    if not isinstance(record["annotators"], list) or not isinstance(record["claims"], list):
        raise LabelSetError("annotators and claims must be lists.")

    annotations = []
    stated_disagreement = {}
    for raw in record["claims"]:
        entry = _exact(raw, _CLAIM_FIELDS, "a claim label")
        method = entry["resolution_method"]
        if not isinstance(method, str) or method not in ResolutionMethod.__members__:
            raise LabelSetError(f"resolution_method must be one of {', '.join(ResolutionMethod)}.")
        if not isinstance(entry["annotator_labels"], Mapping):
            raise LabelSetError("annotator_labels must be an object.")
        annotation = ClaimAnnotation(
            entry["item_id"],
            entry["claim_id"],
            dict(entry["annotator_labels"]),
            entry["final_label"],
            ResolutionMethod(method),
            entry["resolution_ref"],
        )
        annotations.append(annotation)
        stated_disagreement[(annotation.item_id, annotation.claim_id)] = entry["disagreement"]

    try:
        label_set = build_label_set(
            item_set,
            annotations,
            annotators=tuple(record["annotators"]),
            label_origin=record["label_origin"],
            annotation_isolation_attested=record["annotation_isolation_attested"],
        )
    except TypeError as exc:
        raise LabelSetError(str(exc)) from None

    if record["annotator_count"] != label_set.annotator_count or isinstance(record["annotator_count"], bool):
        raise LabelSetError("annotator_count does not equal the number of annotators.")
    for annotation in label_set.annotations:
        if stated_disagreement[(annotation.item_id, annotation.claim_id)] is not annotation.disagreement:
            raise LabelSetError(f"the disagreement flag of claim {annotation.item_id}/{annotation.claim_id} is wrong.")
    if record["disagreement_count"] != label_set.disagreement_count or isinstance(record["disagreement_count"], bool):
        raise LabelSetError("disagreement_count does not equal the recomputed count.")

    answers = record["answers"]
    if not isinstance(answers, list):
        raise LabelSetError("answers must be a list.")
    derived = dict(label_set.answer_labels)
    stated = {}
    for raw in answers:
        entry = _exact(raw, _ANSWER_FIELDS, "an answer label")
        stated[entry["item_id"]] = entry["answer_label"]
    if len(stated) != len(answers) or set(stated) != set(derived):
        raise LabelSetError("answers must list exactly the items of the item set, once each.")
    for item_id, label in derived.items():
        if stated[item_id] != label.value:
            raise LabelSetError(f"the answer_label of item {item_id} is not the roll-up of its final claim labels.")

    result = label_set.agreement
    if _number(record["percent_agreement"]) != result.percent_agreement:
        raise LabelSetError("percent_agreement is missing or does not equal the recomputed value.")
    status = record["cohen_kappa_status"]
    if not isinstance(status, str) or status not in KappaStatus.__members__:
        raise LabelSetError(f"cohen_kappa_status must be one of {', '.join(KappaStatus)}.")
    kappa = record["cohen_kappa"]
    if (status == KappaStatus.DEFINED.value) == (kappa is None):
        raise LabelSetError("cohen_kappa contradicts its status: finite when DEFINED, null when undefined.")
    if status != result.cohen_kappa_status.value:
        raise LabelSetError("cohen_kappa_status does not equal the recomputed status; cohen_kappa is inconsistent.")
    if kappa is not None and _number(kappa) != result.cohen_kappa:
        raise LabelSetError("cohen_kappa does not equal the recomputed value.")
    return label_set


__all__ = [
    "LABEL_ORIGIN_HUMAN",
    "LABEL_SET_SCHEMA_VERSION",
    "MIN_ANNOTATORS",
    "Agreement",
    "ClaimAnnotation",
    "KappaStatus",
    "LabelSet",
    "LabelSetError",
    "ResolutionMethod",
    "agreement",
    "build_label_set",
    "label_set_from_payload",
]
