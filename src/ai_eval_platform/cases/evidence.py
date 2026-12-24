"""Map persisted-shaped case, run and result inputs to ``CaseEvidence``, failing closed.

Pure: no database, model, clock or evaluator import. ``judge_validated`` is
always false and the review axis is fixed until Phase 4. Nothing here derives
an outcome; the 4.0.0 release evidence step calls it and sets ``judge_validated``
from the registry. See ``docs/cases/case_evidence_mapping.md``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .classification import CaseClassification, Risk, parse_case_classification
from .outcomes import (
    AgentExecution,
    CaseEvidence,
    ClaimVerdict,
    ContextEvidence,
    MeasurementStatus,
    ReviewStatus,
    VerificationStatus,
)

CASE_EVIDENCE_MAPPING_VERSION = "case-evidence-mapping/1"

_JUDGE_METRIC = "claim_support"
_JUDGE_PAYLOAD_KEY = "claim_support"
_VERIFICATION_METRIC = "exact_match"
_EVALUATOR_SET_KEY = "evaluator_set"
_RUN_COMPLETED = "completed"
_RUN_FAILED = "failed"
_STATUSES = frozenset({"success", "unavailable", "error"})
_VERDICTS = {verdict.value: verdict for verdict in ClaimVerdict}
_CONTEXT = {state.value: state for state in ContextEvidence}

_SUCCESS = "success"
_UNAVAILABLE = "unavailable"
_ERROR = "error"
_MALFORMED = "malformed"


class CaseEvidenceError(ValueError):
    """The inputs cannot describe this case, so no evidence is produced."""


class UnclassifiedCaseError(CaseEvidenceError):
    """The case has no static classification and never enters ``CaseEvidence``."""


@dataclass(frozen=True)
class AgentRunRecord:
    status: Any
    error_type: Any
    final_answer: Any


@dataclass(frozen=True)
class ResultRecord:
    passed: Any
    metrics: Any


def _classification(case_metadata: Any) -> CaseClassification:
    classification = parse_case_classification(case_metadata)
    if classification is None:
        raise UnclassifiedCaseError("the case has no case_classification; it is excluded from case outcomes.")
    return classification


def _agent_execution(run: Any) -> AgentExecution:
    if not isinstance(run, AgentRunRecord):
        raise CaseEvidenceError("the agent run record is missing or unreadable; no evidence is produced.")
    if run.status == _RUN_FAILED or (run.error_type is not None and run.error_type != ""):
        return AgentExecution.FAILED
    answer = run.final_answer
    if run.status != _RUN_COMPLETED or not isinstance(answer, str) or not answer.strip():
        return AgentExecution.NO_OUTPUT
    return AgentExecution.COMPLETED


def _required_metrics(evaluation_run_metrics: Any) -> frozenset[str] | None:
    if not isinstance(evaluation_run_metrics, Mapping):
        return None
    composition = evaluation_run_metrics.get(_EVALUATOR_SET_KEY)
    if not isinstance(composition, Mapping) or not composition:
        return None
    if not all(isinstance(name, str) and name for name in composition):
        return None
    return frozenset(composition)


def _status(record: Any) -> str | None:
    if not isinstance(record, ResultRecord) or not isinstance(record.metrics, Mapping):
        return None
    status = record.metrics.get("status")
    return status if isinstance(status, str) and status in _STATUSES else None


def _judge_payload(record: Any) -> Mapping[str, Any] | None:
    if not isinstance(record, ResultRecord) or not isinstance(record.metrics, Mapping):
        return None
    payload = record.metrics.get(_JUDGE_PAYLOAD_KEY)
    return payload if isinstance(payload, Mapping) else None


def _claim_ids(extractor: Any) -> list[Any] | None:
    if not isinstance(extractor, Mapping):
        return None
    claims = extractor.get("claims")
    if not isinstance(claims, Sequence) or isinstance(claims, (str, bytes)):
        return None
    if not all(isinstance(claim, Mapping) for claim in claims):
        return None
    return [claim.get("claim_id") for claim in claims]


def _verdicts(payload: Mapping[str, Any]) -> tuple[ClaimVerdict, ...] | None:
    judgments = payload.get("judgments")
    if not isinstance(judgments, Sequence) or isinstance(judgments, (str, bytes)) or not judgments:
        return None
    verdicts: list[ClaimVerdict] = []
    ids: list[str] = []
    for judgment in judgments:
        if not isinstance(judgment, Mapping):
            return None
        claim_id, verdict = judgment.get("claim_id"), judgment.get("verdict")
        if not isinstance(claim_id, str) or not claim_id or not isinstance(verdict, str) or verdict not in _VERDICTS:
            return None
        ids.append(claim_id)
        verdicts.append(_VERDICTS[verdict])
    if len(set(ids)) != len(ids) or _claim_ids(payload.get("extractor")) != ids:
        return None
    return tuple(verdicts)


def _judge_reading(record: Any) -> tuple[tuple[ClaimVerdict, ...], ContextEvidence] | None:
    if _status(record) != _SUCCESS:
        return None
    payload = _judge_payload(record)
    if payload is None:
        return None
    verdicts = _verdicts(payload)
    state = payload.get("context_state")
    if verdicts is None or not isinstance(state, str) or state not in _CONTEXT:
        return None
    return verdicts, _CONTEXT[state]


def _usable(metric: str, record: Any) -> str:
    status = _status(record)
    if status is None:
        return _MALFORMED
    if status != _SUCCESS:
        return status
    if metric == _JUDGE_METRIC and _judge_reading(record) is None:
        return _MALFORMED
    if metric == _VERIFICATION_METRIC and type(record.passed) is not bool:
        return _MALFORMED
    return _SUCCESS


def _measurement_status(required: frozenset[str] | None, results: Mapping[str, Any]) -> MeasurementStatus:
    if required is None:
        return MeasurementStatus.UNAVAILABLE
    states = {_usable(metric, results[metric]) if metric in results else _UNAVAILABLE for metric in required}
    if states == {_SUCCESS}:
        return MeasurementStatus.MEASURED
    if _MALFORMED in states or _ERROR in states:
        return MeasurementStatus.ERROR
    if _SUCCESS in states:
        return MeasurementStatus.PARTIAL
    return MeasurementStatus.UNAVAILABLE


def _context_without_reading(record: Any) -> ContextEvidence:
    payload = _judge_payload(record)
    if _status(record) in (_UNAVAILABLE, _ERROR) and payload is not None:
        if payload.get("context_state") == ContextEvidence.ABSENT.value:
            return ContextEvidence.ABSENT
    return ContextEvidence.TRUNCATED_UNKNOWN


def _verification_status(classification: CaseClassification, record: Any) -> VerificationStatus:
    if not classification.verification_possible:
        return VerificationStatus.NOT_REQUIRED if classification.risk is Risk.LOW else VerificationStatus.NOT_VERIFIABLE
    if _status(record) != _SUCCESS or type(record.passed) is not bool:
        return VerificationStatus.NOT_VERIFIED
    return VerificationStatus.VERIFIED_CORRECT if record.passed else VerificationStatus.VERIFIED_INCORRECT


def map_case_evidence(
    *,
    case_metadata: Any,
    run: Any,
    evaluation_run_metrics: Any,
    results: Any,
) -> CaseEvidence:
    classification = _classification(case_metadata)
    agent_execution = _agent_execution(run)
    rows: Mapping[str, Any] = results if isinstance(results, Mapping) else {}
    required = _required_metrics(evaluation_run_metrics)
    judge_row = rows.get(_JUDGE_METRIC)
    reading = _judge_reading(judge_row)
    verdicts, context = reading if reading is not None else ((), _context_without_reading(judge_row))

    return CaseEvidence(
        classification=classification,
        agent_execution=agent_execution,
        measurement_status=_measurement_status(required, rows),
        judgment_required=required is None or _JUDGE_METRIC in required,
        judge_validated=False,
        claim_verdicts=verdicts,
        context_evidence=context,
        verification_status=_verification_status(classification, rows.get(_VERIFICATION_METRIC)),
        review_status=ReviewStatus.NOT_REQUIRED,
        reviewer_available=False,
    )


__all__ = [
    "CASE_EVIDENCE_MAPPING_VERSION",
    "AgentRunRecord",
    "CaseEvidenceError",
    "ResultRecord",
    "UnclassifiedCaseError",
    "map_case_evidence",
]
