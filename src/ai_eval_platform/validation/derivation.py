"""Pure ``judge_validated`` derivation (plan section 6 as amended by sections 13 and 14).

No database, file, environment, network or clock access: the caller passes every input, including ``now``.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from numbers import Real
from typing import Any

from .canonical import canonical_json, is_hex64, sha256_hex
from .item_set import ItemSet, RiskAssignment, RiskLevel
from .judge_outcomes import JudgeOutcome
from .labels import MIN_ANNOTATORS, LabelSet, label_set_from_payload
from .rates import FALSE_ACCEPT_LIMITS, FALSE_REJECT_LIMITS, RateStage, stratum_rates
from .strata import JudgeReceipt, stratum_evidence

APPROVED_CONFIDENCE_LEVEL = 0.95
MAX_VALIDITY = timedelta(days=180)
CHECK_ORDER = tuple(range(1, 13))


class ReasonCode(StrEnum):
    VALIDATED = "VALIDATED"
    REQUEST_INVALID = "REQUEST_INVALID"
    MANIFEST_MISSING = "MANIFEST_MISSING"
    MANIFEST_HASH_MISMATCH = "MANIFEST_HASH_MISMATCH"
    MANIFEST_METRIC_MISMATCH = "MANIFEST_METRIC_MISMATCH"
    MODEL_BINDING_UNPINNED = "MODEL_BINDING_UNPINNED"
    RECORD_MISSING = "RECORD_MISSING"
    RECORD_TENANT_MISMATCH = "RECORD_TENANT_MISMATCH"
    RECORD_CONTENT_HASH_MISMATCH = "RECORD_CONTENT_HASH_MISMATCH"
    ITEM_SET_HASH_MISMATCH = "ITEM_SET_HASH_MISMATCH"
    RECORD_LABEL_SET_HASH_MISMATCH = "RECORD_LABEL_SET_HASH_MISMATCH"
    RISK_ASSIGNMENT_HASH_MISMATCH = "RISK_ASSIGNMENT_HASH_MISMATCH"
    RECORD_IDENTITY_MISMATCH = "RECORD_IDENTITY_MISMATCH"
    RECORD_SUPERSEDED = "RECORD_SUPERSEDED"
    RECORD_REVOKED = "RECORD_REVOKED"
    PILOT_REJECTED = "PILOT_REJECTED"
    PILOT_INCONCLUSIVE = "PILOT_INCONCLUSIVE"
    RECORD_REJECTED = "RECORD_REJECTED"
    RECORD_INCONCLUSIVE = "RECORD_INCONCLUSIVE"
    RECORD_INVALID = "RECORD_INVALID"
    STUDY_REGISTRATION_INVALID = "STUDY_REGISTRATION_INVALID"
    PROVENANCE_HASH_MISMATCH = "PROVENANCE_HASH_MISMATCH"
    PRIOR_ITEM_SET_EXPOSURE = "PRIOR_ITEM_SET_EXPOSURE"
    TUNING_OVERLAP = "TUNING_OVERLAP"
    LABEL_EVIDENCE_INVALID = "LABEL_EVIDENCE_INVALID"
    RECORD_STATISTICS_INCONSISTENT = "RECORD_STATISTICS_INCONSISTENT"
    PLANTED_ONLY_BAD_ANSWERS = "PLANTED_ONLY_BAD_ANSWERS"
    RECORD_INELIGIBLE = "RECORD_INELIGIBLE"
    VALIDITY_PERIOD_INVALID = "VALIDITY_PERIOD_INVALID"
    RECORD_NOT_YET_VALID = "RECORD_NOT_YET_VALID"
    RECORD_EXPIRED = "RECORD_EXPIRED"


class RecordType(StrEnum):
    PILOT = "PILOT"
    VALIDATION = "VALIDATION"
    CORRECTION = "CORRECTION"
    REVOCATION = "REVOCATION"


class RecordStatus(StrEnum):
    PILOT_REJECTED = "PILOT_REJECTED"
    PILOT_INCONCLUSIVE = "PILOT_INCONCLUSIVE"
    VALIDATED = "VALIDATED"
    REJECTED = "REJECTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    REVOKED = "REVOKED"


class StudyKind(StrEnum):
    PILOT = "PILOT"
    CONFIRMATORY = "CONFIRMATORY"


class ModelBindingKind(StrEnum):
    IMMUTABLE_MODEL_ID = "IMMUTABLE_MODEL_ID"
    PINNED_PROVIDER_REVISION = "PINNED_PROVIDER_REVISION"
    LOCAL_WEIGHTS_DIGEST = "LOCAL_WEIGHTS_DIGEST"
    MUTABLE_ALIAS = "MUTABLE_ALIAS"


PINNED_BINDING_KINDS = frozenset(
    {
        ModelBindingKind.IMMUTABLE_MODEL_ID.value,
        ModelBindingKind.PINNED_PROVIDER_REVISION.value,
        ModelBindingKind.LOCAL_WEIGHTS_DIGEST.value,
    }
)

_ALLOWED_STATUSES = {
    RecordType.REVOCATION.value: {RecordStatus.REVOKED.value},
    RecordType.PILOT.value: {RecordStatus.PILOT_REJECTED.value, RecordStatus.PILOT_INCONCLUSIVE.value},
    RecordType.VALIDATION.value: {
        RecordStatus.VALIDATED.value,
        RecordStatus.REJECTED.value,
        RecordStatus.INCONCLUSIVE.value,
    },
    RecordType.CORRECTION.value: {status.value for status in RecordStatus if status is not RecordStatus.REVOKED},
}
_STATUS_REASON = {
    RecordStatus.REVOKED.value: ReasonCode.RECORD_REVOKED,
    RecordStatus.PILOT_REJECTED.value: ReasonCode.PILOT_REJECTED,
    RecordStatus.PILOT_INCONCLUSIVE.value: ReasonCode.PILOT_INCONCLUSIVE,
    RecordStatus.REJECTED.value: ReasonCode.RECORD_REJECTED,
    RecordStatus.INCONCLUSIVE.value: ReasonCode.RECORD_INCONCLUSIVE,
}


@dataclass(frozen=True)
class JudgeValidationRequest:
    manifest_hash: str
    metric_name: str
    risk_level: str
    tenant_id: str | None


@dataclass(frozen=True)
class ManifestView:
    manifest_hash: str
    canonical_payload: str
    model_binding_kind: str
    model_binding_reference: str


@dataclass(frozen=True)
class StudyView:
    study_id: str
    tenant_id: str | None
    study_kind: str
    manifest_hash: str
    metric_name: str
    item_set_content_hash: str
    risk_assignment_content_hash: str
    planned_answer_count: int
    confidence_level: float
    false_accept_limits: tuple[tuple[str, float], ...]
    false_reject_limit: float
    attempt_ordinal: int
    registered_at: datetime


@dataclass(frozen=True)
class StudyRegistration:
    study_id: str
    attempt_ordinal: int


@dataclass(frozen=True)
class ExposureView:
    study_id: str
    manifest_hash: str
    item_set_content_hash: str
    seen_at: datetime
    unresolved_error_count: int


@dataclass(frozen=True)
class ValidationRecordView:
    record_id: str
    tenant_id: str | None
    record_type: str
    status: str
    prior_record_id: str | None
    study_id: str | None
    manifest_hash: str
    metric_name: str
    risk_level: str
    model_binding_kind: str
    model_binding_reference: str
    item_set_content_hash: str
    risk_assignment_content_hash: str | None
    label_content_hash: str | None
    dataset_version_id: str | None
    dataset_content_hash: str | None
    earlier_attempt_count: int
    prior_tested_manifest_hashes: tuple[str, ...]
    item_set_had_prior_results: bool
    tuning_content_hashes: tuple[str, ...]
    provenance_attestation: str | None
    confidence_level: float | None
    false_accept_count: int | None
    false_accept_denominator: int | None
    false_accept_lower: float | None
    false_accept_upper: float | None
    false_accept_limit: float | None
    false_accept_sensitivity_denominator: int | None
    false_accept_sensitivity_lower: float | None
    false_accept_sensitivity_upper: float | None
    false_reject_count: int | None
    false_reject_denominator: int | None
    false_reject_lower: float | None
    false_reject_upper: float | None
    false_reject_limit: float | None
    excluded_unclear_count: int | None
    sample_answer_count: int | None
    unresolved_judge_error_count: int | None
    resolved_judge_error_count: int | None
    unreadable_reply_count: int | None
    abstention_count: int | None
    ambiguous_answer_count: int | None
    ambiguous_verdict_count: int | None
    outcome_counts_by_label: Mapping[str, Mapping[str, int]] | None
    real_bad_answer_count: int | None
    planted_bad_answer_count: int | None
    synthetic_bad_answer_count: int | None
    valid_from: datetime
    valid_until: datetime | None
    content_hash: str
    is_current_tip: bool


@dataclass(frozen=True)
class EvidenceBundle:
    item_set: ItemSet | None
    risk_assignment: RiskAssignment | None
    label_set: object
    label_set_tenant_id: str | None
    study: StudyView | None
    registrations: tuple[StudyRegistration, ...]
    exposures: tuple[ExposureView, ...]
    receipts: tuple[JudgeReceipt, ...]
    dataset_content_hash: str | None


@dataclass(frozen=True)
class JudgeValidationDecision:
    validated: bool
    reason_code: ReasonCode
    record_id: str | None
    record_content_hash: str | None
    manifest_hash: str
    metric_name: str
    risk_level: str


_UNSEALED = frozenset({"content_hash", "is_current_tip"})


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def record_payload(record: ValidationRecordView) -> dict[str, Any]:
    return {
        field.name: _plain(getattr(record, field.name))
        for field in dataclasses.fields(ValidationRecordView)
        if field.name not in _UNSEALED
    }


def record_content_hash(record: ValidationRecordView) -> str:
    return sha256_hex(canonical_json(record_payload(record)))


def seal_record(record: ValidationRecordView) -> ValidationRecordView:
    return dataclasses.replace(record, content_hash=record_content_hash(record))


def _aware_utc(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() == timedelta(0)


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _name(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _int(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _real(value: object, expected: float | None) -> bool:
    if expected is None:
        return value is None
    return not isinstance(value, bool) and isinstance(value, Real) and float(value) == expected


def _approved_limits(limits: object) -> bool:
    if not isinstance(limits, Mapping) or set(limits) != set(FALSE_ACCEPT_LIMITS):
        return False
    return all(_real(limits[level], FALSE_ACCEPT_LIMITS[level]) for level in FALSE_ACCEPT_LIMITS)


@dataclass(frozen=True)
class _Inputs:
    request: Any
    manifest: Any
    record: Any
    evidence: Any
    now: Any
    confidence_level: Any
    false_accept_limits: Any
    false_reject_limit: Any


def _check_request(c: _Inputs) -> ReasonCode | None:
    request = c.request
    if not isinstance(request, JudgeValidationRequest):
        return ReasonCode.REQUEST_INVALID
    if not is_hex64(request.manifest_hash) or not _name(request.metric_name):
        return ReasonCode.REQUEST_INVALID
    if not isinstance(request.risk_level, str) or request.risk_level not in RiskLevel.__members__:
        return ReasonCode.REQUEST_INVALID
    if request.tenant_id is not None and not _name(request.tenant_id):
        return ReasonCode.REQUEST_INVALID
    if not _aware_utc(c.now):
        return ReasonCode.REQUEST_INVALID
    if not _real(c.confidence_level, APPROVED_CONFIDENCE_LEVEL) or not _approved_limits(c.false_accept_limits):
        return ReasonCode.REQUEST_INVALID
    if not _real(c.false_reject_limit, FALSE_REJECT_LIMITS[request.risk_level]):
        return ReasonCode.REQUEST_INVALID
    if c.manifest is not None and not isinstance(c.manifest, ManifestView):
        return ReasonCode.REQUEST_INVALID
    if c.record is not None and not isinstance(c.record, ValidationRecordView):
        return ReasonCode.REQUEST_INVALID
    if c.evidence is not None and not isinstance(c.evidence, EvidenceBundle):
        return ReasonCode.REQUEST_INVALID
    return None


def _check_manifest(c: _Inputs) -> ReasonCode | None:
    manifest = c.manifest
    if manifest is None:
        return ReasonCode.MANIFEST_MISSING
    text = manifest.canonical_payload
    payload = json.loads(text)
    if canonical_json(payload) != text:
        return ReasonCode.MANIFEST_HASH_MISMATCH
    if not (sha256_hex(text) == manifest.manifest_hash == c.request.manifest_hash):
        return ReasonCode.MANIFEST_HASH_MISMATCH
    if not isinstance(payload, Mapping) or payload.get("metric_name") != c.request.metric_name:
        return ReasonCode.MANIFEST_METRIC_MISMATCH
    return None


def _check_binding(c: _Inputs) -> ReasonCode | None:
    kind = c.manifest.model_binding_kind
    reference = c.manifest.model_binding_reference
    if not isinstance(kind, str) or kind not in PINNED_BINDING_KINDS or not _name(reference):
        return ReasonCode.MODEL_BINDING_UNPINNED
    if kind == ModelBindingKind.LOCAL_WEIGHTS_DIGEST.value and not is_hex64(reference):
        return ReasonCode.MODEL_BINDING_UNPINNED
    return None


def _check_scope(c: _Inputs) -> ReasonCode | None:
    if c.record is None:
        return ReasonCode.RECORD_MISSING
    tenant = c.record.tenant_id
    if tenant is not None and not isinstance(tenant, str):
        return ReasonCode.RECORD_TENANT_MISMATCH
    if tenant != c.request.tenant_id:
        return ReasonCode.RECORD_TENANT_MISMATCH
    return None


def _check_hashes(c: _Inputs) -> ReasonCode | None:
    record = c.record
    if record_content_hash(record) != record.content_hash:
        return ReasonCode.RECORD_CONTENT_HASH_MISMATCH
    if record.record_type == RecordType.REVOCATION.value:
        return None
    evidence = c.evidence
    item_set = evidence.item_set if evidence is not None else None
    if not isinstance(item_set, ItemSet) or item_set.content_hash != record.item_set_content_hash:
        return ReasonCode.ITEM_SET_HASH_MISMATCH
    label_set = evidence.label_set
    if label_set is None or record.label_content_hash is None or label_set.content_hash != record.label_content_hash:
        return ReasonCode.RECORD_LABEL_SET_HASH_MISMATCH
    risk = evidence.risk_assignment
    if (
        not isinstance(risk, RiskAssignment)
        or risk.content_hash != record.risk_assignment_content_hash
        or risk.item_set_content_hash != record.item_set_content_hash
    ):
        return ReasonCode.RISK_ASSIGNMENT_HASH_MISMATCH
    return None


def _check_identity(c: _Inputs) -> ReasonCode | None:
    record, request, manifest = c.record, c.request, c.manifest
    same = (
        record.manifest_hash == request.manifest_hash
        and record.metric_name == request.metric_name
        and record.risk_level == request.risk_level
        and record.model_binding_kind == manifest.model_binding_kind
        and record.model_binding_reference == manifest.model_binding_reference
    )
    return None if same else ReasonCode.RECORD_IDENTITY_MISMATCH


def _check_tip(c: _Inputs) -> ReasonCode | None:
    return None if c.record.is_current_tip is True else ReasonCode.RECORD_SUPERSEDED


def _check_status(c: _Inputs) -> ReasonCode | None:
    record_type, status = c.record.record_type, c.record.status
    if not isinstance(record_type, str) or not isinstance(status, str):
        return ReasonCode.RECORD_INVALID
    if status not in _ALLOWED_STATUSES.get(record_type, set()):
        return ReasonCode.RECORD_INVALID
    if status != RecordStatus.VALIDATED.value:
        return _STATUS_REASON[status]
    study = c.evidence.study if c.evidence is not None else None
    if study is not None and study.study_kind != StudyKind.CONFIRMATORY.value:
        return ReasonCode.RECORD_INVALID
    return None


def _first_own_exposure(c: _Inputs) -> datetime | None:
    own = [exposure for exposure in c.evidence.exposures if exposure.study_id == c.evidence.study.study_id]
    return min(exposure.seen_at for exposure in own) if own else None


def _study_consistent(c: _Inputs) -> bool:
    record, evidence, study = c.record, c.evidence, c.evidence.study
    if not isinstance(study, StudyView):
        return False
    same_identity = (
        study.study_id == record.study_id
        and study.tenant_id == record.tenant_id
        and study.study_kind == StudyKind.CONFIRMATORY.value
        and study.manifest_hash == record.manifest_hash
        and study.metric_name == record.metric_name
        and study.item_set_content_hash == record.item_set_content_hash
        and study.risk_assignment_content_hash == record.risk_assignment_content_hash
        and _int(study.planned_answer_count, evidence.item_set.item_count)
        and _real(study.confidence_level, c.confidence_level)
        and _approved_limits(dict(study.false_accept_limits))
        and _real(study.false_reject_limit, c.false_reject_limit)
    )
    if not same_identity:
        return False
    exposures = evidence.exposures
    if not all(isinstance(exposure, ExposureView) and _aware(exposure.seen_at) for exposure in exposures):
        return False
    if any(exposure.item_set_content_hash != record.item_set_content_hash for exposure in exposures):
        return False
    own = [exposure for exposure in exposures if exposure.study_id == study.study_id]
    if not own or any(exposure.manifest_hash != record.manifest_hash for exposure in own):
        return False
    if not _aware(study.registered_at) or not study.registered_at < min(exposure.seen_at for exposure in own):
        return False
    latest = max(own, key=lambda exposure: exposure.seen_at)
    if not _int(latest.unresolved_error_count, 0) or not _int(record.unresolved_judge_error_count, 0):
        return False
    if any(not isinstance(receipt, JudgeReceipt) or receipt.outcome is JudgeOutcome.ERROR for receipt in evidence.receipts):
        return False
    attestation = record.provenance_attestation
    return isinstance(attestation, str) and bool(attestation.strip())


def _attempts_consistent(c: _Inputs) -> bool:
    record, study = c.record, c.evidence.study
    registrations = c.evidence.registrations
    if not all(isinstance(entry, StudyRegistration) and type(entry.attempt_ordinal) is int for entry in registrations):
        return False
    ordinals = [entry.attempt_ordinal for entry in registrations]
    if len(set(ordinals)) != len(ordinals) or len({entry.study_id for entry in registrations}) != len(ordinals):
        return False
    if (study.study_id, study.attempt_ordinal) not in {(entry.study_id, entry.attempt_ordinal) for entry in registrations}:
        return False
    earlier = sum(1 for ordinal in ordinals if ordinal < study.attempt_ordinal)
    return _int(record.earlier_attempt_count, earlier) and earlier == study.attempt_ordinal - 1


def _canonical_hashes(values: object) -> bool:
    return (
        isinstance(values, tuple)
        and all(is_hex64(value) for value in values)
        and list(values) == sorted(set(values))
    )


def _check_study(c: _Inputs) -> ReasonCode | None:
    record, evidence = c.record, c.evidence
    if not _study_consistent(c):
        return ReasonCode.STUDY_REGISTRATION_INVALID
    item_set = evidence.item_set
    hashes = item_set.source_document_content_hashes
    if len(hashes) != item_set.item_count or len(set(hashes)) != len(hashes):
        return ReasonCode.ITEM_SET_HASH_MISMATCH
    if record.dataset_version_id is None:
        if record.dataset_content_hash is not None or evidence.dataset_content_hash is not None:
            return ReasonCode.PROVENANCE_HASH_MISMATCH
    elif (
        not is_hex64(record.dataset_content_hash)
        or record.dataset_content_hash != evidence.dataset_content_hash
        or item_set.dataset_version_id != record.dataset_version_id
    ):
        return ReasonCode.PROVENANCE_HASH_MISMATCH
    first_seen = _first_own_exposure(c)
    others = [
        exposure
        for exposure in evidence.exposures
        if exposure.study_id != evidence.study.study_id and exposure.seen_at <= first_seen
    ]
    if others or record.item_set_had_prior_results is not False or record.prior_tested_manifest_hashes != ():
        return ReasonCode.PRIOR_ITEM_SET_EXPOSURE
    if not _attempts_consistent(c):
        return ReasonCode.STUDY_REGISTRATION_INVALID
    tuning = record.tuning_content_hashes
    if not _canonical_hashes(tuning):
        return ReasonCode.TUNING_OVERLAP
    if set(tuning) & ({record.item_set_content_hash} | set(record.prior_tested_manifest_hashes)):
        return ReasonCode.TUNING_OVERLAP
    return None


def _check_labels(c: _Inputs) -> ReasonCode | None:
    record, evidence = c.record, c.evidence
    label_set = evidence.label_set
    if not isinstance(label_set, LabelSet):
        return ReasonCode.LABEL_EVIDENCE_INVALID
    if evidence.label_set_tenant_id != record.tenant_id:
        return ReasonCode.LABEL_EVIDENCE_INVALID
    if label_set.item_set_content_hash != record.item_set_content_hash:
        return ReasonCode.LABEL_EVIDENCE_INVALID
    rebuilt = label_set_from_payload(evidence.item_set, label_set.payload())
    if rebuilt.content_hash != record.label_content_hash or rebuilt.annotator_count < MIN_ANNOTATORS:
        return ReasonCode.LABEL_EVIDENCE_INVALID
    return None


def _plain_counts(table: object) -> object:
    if not isinstance(table, Mapping):
        return None
    result = {}
    for label, row in table.items():
        if not isinstance(row, Mapping) or not all(type(count) is int for count in row.values()):
            return None
        result[label] = dict(row)
    return result


def _check_statistics(c: _Inputs) -> ReasonCode | None:
    record, evidence = c.record, c.evidence
    level = record.risk_level
    strat = stratum_evidence(
        evidence.item_set, evidence.risk_assignment, dict(evidence.label_set.answer_labels), evidence.receipts, level
    )
    rates = stratum_rates(strat.counts, level, confidence_level=c.confidence_level)
    counts = strat.counts
    consistent = (
        _real(record.confidence_level, c.confidence_level)
        and _real(record.false_accept_limit, c.false_accept_limits[level])
        and _real(record.false_reject_limit, c.false_reject_limit)
        and _int(record.false_accept_count, counts.false_accept)
        and _int(record.false_accept_denominator, counts.d_fa_all)
        and _real(record.false_accept_lower, rates.false_accept_all.lower)
        and _real(record.false_accept_upper, rates.false_accept_all.upper)
        and _int(record.false_accept_sensitivity_denominator, counts.d_fa_sens)
        and _real(record.false_accept_sensitivity_lower, rates.false_accept_sensitivity.lower)
        and _real(record.false_accept_sensitivity_upper, rates.false_accept_sensitivity.upper)
        and _int(record.false_reject_count, counts.false_reject)
        and _int(record.false_reject_denominator, counts.d_fr)
        and _real(record.false_reject_lower, rates.false_reject.lower)
        and _real(record.false_reject_upper, rates.false_reject.upper)
        and _int(record.excluded_unclear_count, counts.excluded_unclear)
        and _int(record.sample_answer_count, counts.bad + counts.good + counts.excluded_unclear)
        and type(record.resolved_judge_error_count) is int
        and record.resolved_judge_error_count >= 0
        and _int(record.unreadable_reply_count, strat.unreadable_reply_count)
        and _int(record.abstention_count, strat.abstention_count)
        and _int(record.ambiguous_answer_count, strat.ambiguous_answer_count)
        and _int(record.ambiguous_verdict_count, counts.ambiguous_verdict_count)
        and _plain_counts(record.outcome_counts_by_label) == _plain_counts(counts.outcome_counts_by_label)
        and _int(record.real_bad_answer_count, strat.real_bad_answer_count)
        and _int(record.planted_bad_answer_count, strat.planted_bad_answer_count)
        and _int(record.synthetic_bad_answer_count, strat.synthetic_bad_answer_count)
        and strat.real_bad_answer_count + strat.planted_bad_answer_count + strat.synthetic_bad_answer_count
        == counts.bad
    )
    if not consistent:
        return ReasonCode.RECORD_STATISTICS_INCONSISTENT
    if counts.bad > 0 and strat.planted_bad_answer_count == counts.bad:
        return ReasonCode.PLANTED_ONLY_BAD_ANSWERS
    if strat.real_bad_answer_count < 1:
        return ReasonCode.RECORD_INELIGIBLE
    if rates.stage is not RateStage.ALL_PASS:
        return ReasonCode.RECORD_INELIGIBLE
    return None


def _check_validity(c: _Inputs) -> ReasonCode | None:
    start, end = c.record.valid_from, c.record.valid_until
    if not _aware(start) or not _aware(end) or not start < end or end > start + MAX_VALIDITY:
        return ReasonCode.VALIDITY_PERIOD_INVALID
    if c.now < start:
        return ReasonCode.RECORD_NOT_YET_VALID
    if c.now >= end:
        return ReasonCode.RECORD_EXPIRED
    return None


_CHECKS = (
    (_check_request, ReasonCode.REQUEST_INVALID),
    (_check_manifest, ReasonCode.MANIFEST_HASH_MISMATCH),
    (_check_binding, ReasonCode.MODEL_BINDING_UNPINNED),
    (_check_scope, ReasonCode.RECORD_TENANT_MISMATCH),
    (_check_hashes, ReasonCode.RECORD_CONTENT_HASH_MISMATCH),
    (_check_identity, ReasonCode.RECORD_IDENTITY_MISMATCH),
    (_check_tip, ReasonCode.RECORD_SUPERSEDED),
    (_check_status, ReasonCode.RECORD_INVALID),
    (_check_study, ReasonCode.STUDY_REGISTRATION_INVALID),
    (_check_labels, ReasonCode.LABEL_EVIDENCE_INVALID),
    (_check_statistics, ReasonCode.RECORD_STATISTICS_INCONSISTENT),
    (_check_validity, ReasonCode.VALIDITY_PERIOD_INVALID),
)


def _text_or_empty(value: object) -> str:
    return value if isinstance(value, str) else ""


def judge_validated(
    request: JudgeValidationRequest,
    manifest: ManifestView | None,
    record: ValidationRecordView | None,
    evidence: EvidenceBundle | None,
    *,
    now: datetime,
    confidence_level: float,
    false_accept_limits: Mapping[str, float],
    false_reject_limit: float,
) -> JudgeValidationDecision:
    inputs = _Inputs(request, manifest, record, evidence, now, confidence_level, false_accept_limits, false_reject_limit)
    names = (
        _text_or_empty(getattr(request, "manifest_hash", None)),
        _text_or_empty(getattr(request, "metric_name", None)),
        _text_or_empty(getattr(request, "risk_level", None)),
    )
    for check, fallback in _CHECKS:
        try:
            reason = check(inputs)
        except (TypeError, ValueError, KeyError, AttributeError, ArithmeticError, RecursionError):
            reason = fallback
        if reason is not None:
            return JudgeValidationDecision(False, reason, None, None, *names)
    return JudgeValidationDecision(True, ReasonCode.VALIDATED, record.record_id, record.content_hash, *names)


__all__ = [
    "APPROVED_CONFIDENCE_LEVEL",
    "CHECK_ORDER",
    "MAX_VALIDITY",
    "PINNED_BINDING_KINDS",
    "EvidenceBundle",
    "ExposureView",
    "JudgeValidationDecision",
    "JudgeValidationRequest",
    "ManifestView",
    "ModelBindingKind",
    "ReasonCode",
    "RecordStatus",
    "RecordType",
    "StudyKind",
    "StudyRegistration",
    "StudyView",
    "ValidationRecordView",
    "judge_validated",
    "record_content_hash",
    "record_payload",
    "seal_record",
]
