"""Validation item set and risk assignment (plan sections 3.1, 3.3, 7.1; amendments E6, E8, F2, F4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .canonical import content_hash, has_surrogate, is_hex64, sha256_hex

ITEM_SET_SCHEMA_VERSION = "validation-item-set/1"
RISK_ASSIGNMENT_SCHEMA_VERSION = "validation-risk-assignment/1"

_ITEM_SET_FIELDS = frozenset({"schema_version", "items"})
_ITEM_SET_OPTIONAL = frozenset({"dataset_version_id"})
_ITEM_FIELDS = frozenset({"item_id", "question", "source_document", "answer", "answer_origin", "claims"})
_DOCUMENT_FIELDS = frozenset({"document_id", "content_hash", "text"})
_CLAIM_FIELDS = frozenset({"claim_id", "text"})
_RISK_FIELDS = frozenset({"schema_version", "item_set_content_hash", "levels"})


class ItemSetError(ValueError):
    pass


class AnswerOrigin(StrEnum):
    REAL_AGENT_OUTPUT = "REAL_AGENT_OUTPUT"
    PLANTED_ERROR = "PLANTED_ERROR"
    SYNTHETIC_NO_PLANTED_ERROR = "SYNTHETIC_NO_PLANTED_ERROR"


class RiskLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


def _identifier(value: object, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ItemSetError(f"{name} must be a non-empty string without surrounding whitespace.")
    if has_surrogate(value):
        raise ItemSetError(f"{name} contains an unpaired surrogate.")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ItemSetError(f"{name} must be non-empty text.")
    if has_surrogate(value):
        raise ItemSetError(f"{name} contains an unpaired surrogate.")
    return value


def _exact(record: object, fields: frozenset[str], where: str, optional: frozenset[str] = frozenset()) -> Mapping:
    if not isinstance(record, Mapping):
        raise ItemSetError(f"{where} must be an object.")
    keys = set(record)
    if not fields <= keys or not keys <= fields | optional:
        raise ItemSetError(f"{where} must have exactly the fields {', '.join(sorted(fields))}.")
    return record


@dataclass(frozen=True)
class SourceDocument:
    document_id: str
    content_hash: str
    text: str

    def __post_init__(self) -> None:
        _identifier(self.document_id, "document_id")
        _text(self.text, "source document text")
        if not is_hex64(self.content_hash):
            raise ItemSetError("the source document content_hash must be 64 lowercase hex characters.")
        if self.content_hash != sha256_hex(self.text):
            raise ItemSetError("the source document content_hash is not the SHA-256 of its text.")


@dataclass(frozen=True)
class ItemClaim:
    claim_id: str
    text: str

    def __post_init__(self) -> None:
        _identifier(self.claim_id, "claim_id")
        _text(self.text, "claim text")


@dataclass(frozen=True)
class ValidationItem:
    item_id: str
    question: str
    source_document: SourceDocument
    answer: str
    answer_origin: AnswerOrigin
    claims: tuple[ItemClaim, ...]

    def __post_init__(self) -> None:
        _identifier(self.item_id, "item_id")
        _text(self.question, "question")
        _text(self.answer, "answer")
        if not isinstance(self.source_document, SourceDocument):
            raise ItemSetError("source_document must be a SourceDocument.")
        if not isinstance(self.answer_origin, AnswerOrigin):
            raise ItemSetError("answer_origin must be an AnswerOrigin.")
        claims = tuple(self.claims)
        if not claims:
            raise ItemSetError(f"item {self.item_id!r} needs at least one claim.")
        if not all(isinstance(claim, ItemClaim) for claim in claims):
            raise ItemSetError("every claim must be an ItemClaim.")
        if len({claim.claim_id for claim in claims}) != len(claims):
            raise ItemSetError(f"item {self.item_id!r} repeats a claim_id.")
        object.__setattr__(self, "claims", tuple(sorted(claims, key=lambda claim: claim.claim_id)))

    @property
    def claim_ids(self) -> tuple[str, ...]:
        return tuple(claim.claim_id for claim in self.claims)

    def payload(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "question": self.question,
            "source_document": {
                "document_id": self.source_document.document_id,
                "content_hash": self.source_document.content_hash,
                "text": self.source_document.text,
            },
            "answer": self.answer,
            "answer_origin": self.answer_origin.value,
            "claims": [{"claim_id": claim.claim_id, "text": claim.text} for claim in self.claims],
        }


@dataclass(frozen=True)
class ItemSet:
    items: tuple[ValidationItem, ...]
    dataset_version_id: str | None = None

    def __post_init__(self) -> None:
        items = tuple(self.items)
        if not items:
            raise ItemSetError("an item set needs at least one item.")
        if not all(isinstance(entry, ValidationItem) for entry in items):
            raise ItemSetError("every item must be a ValidationItem.")
        if len({entry.item_id for entry in items}) != len(items):
            raise ItemSetError("an item_id appears more than once in the item set.")
        hashes = [entry.source_document.content_hash for entry in items]
        if len(set(hashes)) != len(hashes):
            raise ItemSetError("a source document appears more than once; one validation set uses each at most once.")
        if self.dataset_version_id is not None:
            _identifier(self.dataset_version_id, "dataset_version_id")
        object.__setattr__(self, "items", tuple(sorted(items, key=lambda entry: entry.item_id)))

    @property
    def item_count(self) -> int:
        return len(self.items)

    @property
    def item_ids(self) -> tuple[str, ...]:
        return tuple(entry.item_id for entry in self.items)

    @property
    def source_document_content_hashes(self) -> tuple[str, ...]:
        return tuple(sorted(entry.source_document.content_hash for entry in self.items))

    def item(self, item_id: str) -> ValidationItem:
        for entry in self.items:
            if entry.item_id == item_id:
                return entry
        raise KeyError(item_id)

    def payload(self) -> dict[str, Any]:
        return {"schema_version": ITEM_SET_SCHEMA_VERSION, "items": [entry.payload() for entry in self.items]}

    @property
    def content_hash(self) -> str:
        return content_hash(self.payload())


def _wrap(build, *args):
    try:
        return build(*args)
    except ItemSetError:
        raise
    except (TypeError, ValueError) as exc:
        raise ItemSetError(str(exc)) from None


def build_item_set(items: Sequence[ValidationItem], *, dataset_version_id: str | None = None) -> ItemSet:
    return _wrap(ItemSet, tuple(items), dataset_version_id)


def _item_from_payload(record: object, position: int) -> ValidationItem:
    where = f"item {position}"
    entry = _exact(record, _ITEM_FIELDS, where)
    document = _exact(entry["source_document"], _DOCUMENT_FIELDS, f"{where} source_document")
    claims = entry["claims"]
    if not isinstance(claims, list):
        raise ItemSetError(f"{where} claims must be a list.")
    origin = entry["answer_origin"]
    if not isinstance(origin, str) or origin not in AnswerOrigin.__members__:
        raise ItemSetError(f"{where} answer_origin is not one of {', '.join(AnswerOrigin)}.")
    return ValidationItem(
        item_id=entry["item_id"],
        question=entry["question"],
        source_document=SourceDocument(document["document_id"], document["content_hash"], document["text"]),
        answer=entry["answer"],
        answer_origin=AnswerOrigin(origin),
        claims=tuple(
            ItemClaim(claim["claim_id"], claim["text"])
            for claim in (_exact(raw, _CLAIM_FIELDS, f"{where} claim") for raw in claims)
        ),
    )


def item_set_from_payload(payload: object) -> ItemSet:
    record = _exact(payload, _ITEM_SET_FIELDS, "the item set", _ITEM_SET_OPTIONAL)
    if record["schema_version"] != ITEM_SET_SCHEMA_VERSION:
        raise ItemSetError(f"the item set schema_version must be {ITEM_SET_SCHEMA_VERSION}.")
    items = record["items"]
    if not isinstance(items, list):
        raise ItemSetError("the item set items must be a list.")
    parsed = [_wrap(_item_from_payload, raw, position) for position, raw in enumerate(items, start=1)]
    return build_item_set(parsed, dataset_version_id=record.get("dataset_version_id"))


@dataclass(frozen=True)
class RiskAssignment:
    item_set: ItemSet
    levels: tuple[tuple[str, RiskLevel], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.item_set, ItemSet):
            raise ItemSetError("item_set must be an ItemSet.")
        pairs = tuple(self.levels)
        ids = [item_id for item_id, _ in pairs]
        if len(set(ids)) != len(ids) or set(ids) != set(self.item_set.item_ids):
            raise ItemSetError("the risk assignment needs exactly one level for every item of the item set.")
        if not all(isinstance(level, RiskLevel) for _, level in pairs):
            raise ItemSetError(f"every risk level must be one of {', '.join(RiskLevel)}.")
        object.__setattr__(self, "levels", tuple(sorted(pairs)))

    @property
    def item_set_content_hash(self) -> str:
        return self.item_set.content_hash

    def level_of(self, item_id: str) -> RiskLevel:
        return dict(self.levels)[item_id]

    def items_at(self, level: RiskLevel | str) -> tuple[str, ...]:
        return tuple(item_id for item_id, assigned in self.levels if assigned == level)

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": RISK_ASSIGNMENT_SCHEMA_VERSION,
            "item_set_content_hash": self.item_set_content_hash,
            "levels": {item_id: level.value for item_id, level in self.levels},
        }

    @property
    def content_hash(self) -> str:
        return content_hash(self.payload())


def build_risk_assignment(item_set: ItemSet, levels: Mapping[str, str]) -> RiskAssignment:
    if not isinstance(levels, Mapping):
        raise ItemSetError("levels must be an object of item_id to risk level.")
    pairs = []
    for item_id, level in levels.items():
        if not isinstance(level, str) or level not in RiskLevel.__members__:
            raise ItemSetError(f"every risk level must be one of {', '.join(RiskLevel)}.")
        pairs.append((item_id, RiskLevel(level)))
    return _wrap(RiskAssignment, item_set, tuple(pairs))


def risk_assignment_from_payload(item_set: ItemSet, payload: object) -> RiskAssignment:
    record = _exact(payload, _RISK_FIELDS, "the risk assignment")
    if record["schema_version"] != RISK_ASSIGNMENT_SCHEMA_VERSION:
        raise ItemSetError(f"the risk assignment schema_version must be {RISK_ASSIGNMENT_SCHEMA_VERSION}.")
    if record["item_set_content_hash"] != item_set.content_hash:
        raise ItemSetError("the risk assignment belongs to another item set.")
    return build_risk_assignment(item_set, record["levels"])


def blind_view(entry: ValidationItem) -> dict[str, Any]:
    return {
        "item_id": entry.item_id,
        "question": entry.question,
        "source_document": entry.source_document.text,
        "answer": entry.answer,
        "claims": [{"claim_id": claim.claim_id, "text": claim.text} for claim in entry.claims],
    }


__all__ = [
    "ITEM_SET_SCHEMA_VERSION",
    "RISK_ASSIGNMENT_SCHEMA_VERSION",
    "AnswerOrigin",
    "ItemClaim",
    "ItemSet",
    "ItemSetError",
    "RiskAssignment",
    "RiskLevel",
    "SourceDocument",
    "ValidationItem",
    "blind_view",
    "build_item_set",
    "build_risk_assignment",
    "item_set_from_payload",
    "risk_assignment_from_payload",
]
