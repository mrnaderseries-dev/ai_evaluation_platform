from __future__ import annotations
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Any
from sqlalchemy.orm import Session
from ai_eval_platform.release.domain import EvidenceReference
from ai_eval_platform.storage.models import EvaluationResult, EvaluationRun


class EvidenceValidationError(Exception):
    """Base exception for evidence validation failures."""


class ArtifactNotFoundError(EvidenceValidationError):
    """The referenced evaluation result or run does not exist."""


class EvidenceIntegrityError(EvidenceValidationError):
    """The evidence content does not match its recorded digest."""


class EvidenceProvenanceError(EvidenceValidationError):
    """The evidence does not match its declared source or version."""


@dataclass(frozen=True)
class ResolvedEvaluationEvidence:
    """Database records resolved from an evidence reference."""

    result: EvaluationResult
    evaluation_run: EvaluationRun


# The single canonical field set for an evidence digest.
#
# Bundle creation, snapshot re-verification and ``EvidenceIntegrityValidator``
# all call ``evaluation_result_digest``; there must be no second field set,
# otherwise every reference produced by one half fails validation in the other.
_DIGEST_FIELDS: tuple[str, ...] = (
    "evaluation_result_id",
    "evaluation_run_id",
    "metric_name",
    "passed",
    "score",
    "case_id",
    "run_id",
    "predicted_answer",
    "latency_ms",
    "token_usage",
    "evaluator_feedback",
    "failure_category",
    "metrics",
)

_DICT_DIGEST_FIELDS: frozenset[str] = frozenset({"token_usage", "metrics"})


def evaluation_result_digest(result: Any) -> str:
    """Canonical SHA-256 digest of one persisted evaluation result.

    This is the **only** digest used for evidence: the release service stamps
    bundle references with it, and ``EvidenceIntegrityValidator`` recomputes
    it when a decision is made. Changing the field set invalidates every
    previously recorded evidence reference, so it is a versioned change.
    """
    payload = {
        field: (
            getattr(result, field, None) or {}
            if field in _DICT_DIGEST_FIELDS
            else getattr(result, field, None)
        )
        for field in _DIGEST_FIELDS
    }

    canonical_payload = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")

    return hashlib.sha256(canonical_payload).hexdigest()


class DatabaseEvidenceResolver:
    """Resolve evaluation evidence using the current database session."""

    SUPPORTED_EVIDENCE_TYPE = "evaluation_result"

    def __init__(self, session: Session) -> None:
        self._session = session

    def resolve(
        self,
        reference: EvidenceReference,
    ) -> ResolvedEvaluationEvidence:
        if reference.evidence_type != self.SUPPORTED_EVIDENCE_TYPE:
            raise EvidenceValidationError(
                f"Unsupported evidence type: {reference.evidence_type}"
            )

        result = self._session.get(
            EvaluationResult,
            reference.artifact_ref,
        )

        if result is None:
            raise ArtifactNotFoundError(
                f"Evaluation result not found: {reference.artifact_ref}"
            )

        if not result.evaluation_run_id:
            raise EvidenceProvenanceError(
                "Release evidence must reference a persisted evaluation run."
            )

        evaluation_run = self._session.get(
            EvaluationRun,
            result.evaluation_run_id,
        )

        if evaluation_run is None:
            raise ArtifactNotFoundError(
                "The evaluation run associated with the result was not found."
            )

        return ResolvedEvaluationEvidence(
            result=result,
            evaluation_run=evaluation_run,
        )


class EvidenceIntegrityValidator:
    """Validate evidence existence, content integrity, and provenance."""

    def __init__(self, resolver: DatabaseEvidenceResolver) -> None:
        self._resolver = resolver

    def validate(self, reference: EvidenceReference) -> str:
        expected_hash = reference.content_hash

        if not expected_hash:
            raise EvidenceIntegrityError(
                f"Evidence '{reference.evidence_id}' has no recorded hash."
            )

        if re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash) is None:
            raise EvidenceIntegrityError(
                f"Evidence '{reference.evidence_id}' has an invalid SHA-256 format."
            )

        resolved = self._resolver.resolve(reference)
        result = resolved.result
        evaluation_run = resolved.evaluation_run

        actual_hash = evaluation_result_digest(result)

        if not hmac.compare_digest(
            actual_hash,
            expected_hash.lower(),
        ):
            raise EvidenceIntegrityError(
                f"Evidence content hash mismatch: {reference.evidence_id}"
            )

        if reference.run_id and result.run_id != reference.run_id:
            raise EvidenceProvenanceError(
                f"Evidence run reference mismatch: {reference.evidence_id}"
            )

        if evaluation_run.agent_version_id != reference.subject_version_id:
            raise EvidenceProvenanceError(
                f"Evidence version mismatch: {reference.evidence_id}"
            )

        return actual_hash

    def validate_all(
        self,
        references: tuple[EvidenceReference, ...],
    ) -> tuple[str, ...]:
        """Validate every reference; any failure rejects the whole set."""

        verified_hashes: list[str] = []

        for reference in references:
            verified_hashes.append(self.validate(reference))

        return tuple(verified_hashes)


__all__ = [
    "ArtifactNotFoundError",
    "DatabaseEvidenceResolver",
    "EvidenceIntegrityError",
    "EvidenceProvenanceError",
    "EvidenceValidationError",
    "EvidenceIntegrityValidator",
    "ResolvedEvaluationEvidence",
    "evaluation_result_digest",
]
