"""Deterministic split of an agent answer into sentence claims for the claim support judge.

Every non-whitespace character of the answer belongs to exactly one claim, or
the extraction is refused; claims are never dropped, truncated or invented. A
multi-part sentence stays one claim and is marked by the clause-marker rule.
See ``docs/evaluation/claim_support_evaluator.md``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .engines.claim_support_judge import MAX_CLAIM_CHARS, MAX_CLAIMS, Claim
from .failures import MeasurementFailureKind

EXTRACTOR_VERSION = "sentence-split/1"
CLAUSE_RULE_VERSION = "clause-markers/1"

_LINE_BREAK = re.compile(r"[\r\n\u2028\u2029]+")
_SENTENCE_END = re.compile(r"[.!?\u2026]+[\"'\u201d\u2019)\]]*(?=\s|$)")
_CLAUSE_PUNCTUATION = re.compile(r";|(?<!\d):|:(?!\d)")
_CLAUSE_WORDS = re.compile(
    r"\b(?:and|but|or|nor|yet|so|because|although|though|while|whereas|unless|except|if|when|whenever"
    r"|where|then|however|which|who|whom|whose)\b",
    re.IGNORECASE,
)


class ClaimExtractionError(ValueError):
    """The answer could not be split into a complete, judgeable claim list."""

    def __init__(self, message: str, *, reason: str, failure_kind: MeasurementFailureKind) -> None:
        super().__init__(message)
        self.reason = reason
        self.failure_kind = failure_kind


@dataclass(frozen=True)
class ClaimExtraction:
    claims: tuple[Claim, ...]
    multi_clause: tuple[bool, ...]
    version: str = EXTRACTOR_VERSION
    clause_rule_version: str = CLAUSE_RULE_VERSION

    @property
    def multi_clause_claims(self) -> int:
        return sum(1 for flag in self.multi_clause if flag)

    def as_payload(self) -> dict[str, object]:
        return {
            "version": self.version,
            "clause_rule_version": self.clause_rule_version,
            "claim_count": len(self.claims),
            "multi_clause_claims": self.multi_clause_claims,
            "claims": [
                {"claim_id": claim.claim_id, "text": claim.text, "multi_clause": flag}
                for claim, flag in zip(self.claims, self.multi_clause, strict=True)
            ],
        }


def has_multiple_clauses(text: str) -> bool:
    return bool(_CLAUSE_PUNCTUATION.search(text) or _CLAUSE_WORDS.search(text))


def _dense(text: str) -> str:
    return "".join(text.split())


def _segments(answer: str) -> list[str]:
    segments: list[str] = []
    for line in _LINE_BREAK.split(answer):
        start = 0
        for match in _SENTENCE_END.finditer(line):
            segments.append(line[start : match.end()])
            start = match.end()
        segments.append(line[start:])
    return [" ".join(segment.split()) for segment in segments if segment.strip()]


def _has_claim_text(text: str) -> bool:
    return any(character.isalnum() for character in text)


def _merged(segments: list[str]) -> list[str]:
    merged: list[str] = []
    pending: list[str] = []
    for segment in segments:
        if not _has_claim_text(segment):
            if merged:
                merged[-1] = f"{merged[-1]} {segment}"
            else:
                pending.append(segment)
            continue
        merged.append(" ".join([*pending, segment]))
        pending = []
    return merged


def _limit(name: str, value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer.")
    return value


def extract_claims(
    answer: object, *, max_claims: int = MAX_CLAIMS, max_claim_chars: int = MAX_CLAIM_CHARS
) -> ClaimExtraction:
    max_claims = _limit("max_claims", max_claims)
    max_claim_chars = _limit("max_claim_chars", max_claim_chars)

    if not isinstance(answer, str) or not answer.strip():
        raise ClaimExtractionError(
            "there is no answer to split into claims.",
            reason="no_answer",
            failure_kind=MeasurementFailureKind.MISSING_INPUT,
        )

    texts = _merged(_segments(answer))

    if not texts:
        raise ClaimExtractionError(
            "the answer has no letter or digit, so it contains no claim.",
            reason="no_claim_text",
            failure_kind=MeasurementFailureKind.MISSING_INPUT,
        )
    if "".join(_dense(text) for text in texts) != _dense(answer):
        raise ClaimExtractionError(
            "the claims do not cover every character of the answer; no partial claim list is produced.",
            reason="conservation_violated",
            failure_kind=MeasurementFailureKind.INVALID_OUTPUT,
        )
    if len(texts) > max_claims:
        raise ClaimExtractionError(
            f"the answer splits into {len(texts)} claims, more than the limit of {max_claims}; "
            "claims are never truncated.",
            reason="too_many_claims",
            failure_kind=MeasurementFailureKind.MISSING_INPUT,
        )
    for position, text in enumerate(texts, start=1):
        if len(text) > max_claim_chars:
            raise ClaimExtractionError(
                f"claim {position} has {len(text)} characters, more than the limit of {max_claim_chars}; "
                "claims are never truncated.",
                reason="claim_too_long",
                failure_kind=MeasurementFailureKind.MISSING_INPUT,
            )

    return ClaimExtraction(
        claims=tuple(Claim(f"c{position}", text) for position, text in enumerate(texts, start=1)),
        multi_clause=tuple(has_multiple_clauses(text) for text in texts),
    )


__all__ = [
    "CLAUSE_RULE_VERSION",
    "EXTRACTOR_VERSION",
    "ClaimExtraction",
    "ClaimExtractionError",
    "extract_claims",
    "has_multiple_clauses",
]
