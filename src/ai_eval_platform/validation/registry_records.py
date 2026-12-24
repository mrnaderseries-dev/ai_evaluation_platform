"""Build sealed judge validation registry records from verified study evidence (plan sections 4.3, 4.4 and 7.2)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from .canonical import content_hash, is_hex64
from .derivation import (
    APPROVED_CONFIDENCE_LEVEL,
    MAX_VALIDITY,
    EvidenceBundle,
    ExposureView,
    JudgeValidationRequest,
    ManifestView,
    RecordStatus,
    RecordType,
    StudyKind,
    StudyRegistration,
    StudyView,
    ValidationRecordView,
    judge_validated,
    record_payload,
    seal_record,
)
from .item_set import ItemSet, RiskAssignment, RiskLevel
from .judge_outcomes import JudgeOutcome
from .labels import LabelSet
from .rates import FALSE_ACCEPT_LIMITS, FALSE_REJECT_LIMITS, RateStage, stratum_rates
from .strata import JudgeReceipt, stratum_evidence

PILOT_STATUSES = frozenset({RecordStatus.PILOT_REJECTED.value, RecordStatus.PILOT_INCONCLUSIVE.value})
CONFIRMATORY_STATUSES = frozenset(
    {RecordStatus.VALIDATED.value, RecordStatus.REJECTED.value, RecordStatus.INCONCLUSIVE.value}
)
RATE_BREACH_FINDING = "RATE_BREACH"
PILOT_FINDING = "PILOT_NEVER_VALIDATES"


class RegistryRecordError(ValueError):
    pass


@dataclass(frozen=True)
class StudyEvidence:
    study: StudyView
    model_binding_kind: str
    model_binding_reference: str
    tuning_content_hashes: tuple[str, ...]
    provenance_attestation: str
    item_set: ItemSet
    risk_assignment: RiskAssignment
    label_set: LabelSet
    label_set_tenant_id: str | None
    registrations: tuple[StudyRegistration, ...]
    exposures: tuple[ExposureView, ...]
    manifest: ManifestView


@dataclass(frozen=True)
class BuiltRecord:
    record: ValidationRecordView
    eligibility_findings: tuple[str, ...]
    receipts: tuple[JudgeReceipt, ...]


def level_receipts(risk_assignment: RiskAssignment, receipts: Sequence[JudgeReceipt], level: str) -> tuple[JudgeReceipt, ...]:
    ids = set(risk_assignment.items_at(RiskLevel(level)))
    return tuple(sorted((receipt for receipt in receipts if receipt.item_id in ids), key=lambda receipt: receipt.item_id))


def _record_class(record_type: str, study_kind: str) -> str:
    if record_type == RecordType.PILOT.value and study_kind == StudyKind.PILOT.value:
        return StudyKind.PILOT.value
    if record_type == RecordType.VALIDATION.value and study_kind == StudyKind.CONFIRMATORY.value:
        return StudyKind.CONFIRMATORY.value
    if record_type == RecordType.CORRECTION.value and study_kind in {kind.value for kind in StudyKind}:
        return study_kind
    raise RegistryRecordError(f"a {record_type} record cannot be built from a {study_kind} study.")


def check_transition(
    tip: ValidationRecordView | None,
    record_type: str,
    record_class: str | None,
    *,
    item_set_content_hash: str | None = None,
    label_content_hash: str | None = None,
) -> None:
    if tip is None:
        if record_type in {RecordType.PILOT.value, RecordType.VALIDATION.value}:
            return
        raise RegistryRecordError(f"a {record_type} record needs an existing record to follow.")
    status = tip.status
    if status in PILOT_STATUSES:
        if record_type == RecordType.CORRECTION.value and record_class != StudyKind.PILOT.value:
            raise RegistryRecordError("a correction of a pilot stays pilot class and cannot become confirmatory.")
        return
    if status in CONFIRMATORY_STATUSES:
        if record_type == RecordType.PILOT.value:
            raise RegistryRecordError("a pilot cannot supersede confirmatory evidence.")
        if record_type == RecordType.CORRECTION.value and record_class != StudyKind.CONFIRMATORY.value:
            raise RegistryRecordError("a correction of confirmatory evidence must be confirmatory.")
        return
    if status == RecordStatus.REVOKED.value:
        if record_type != RecordType.VALIDATION.value:
            raise RegistryRecordError("after a revocation only a fresh validation can be recorded.")
        if item_set_content_hash == tip.item_set_content_hash or label_content_hash is None:
            raise RegistryRecordError("a revalidation after a revocation needs a different item set and fresh labels.")
        return
    raise RegistryRecordError(f"the current record has an unknown status {status!r}.")


def _with_id(draft: ValidationRecordView) -> ValidationRecordView:
    unnamed = dataclasses.replace(draft, record_id="", content_hash="", is_current_tip=True)
    record_id = content_hash({"kind": "judge_validation_record", "payload": record_payload(unnamed)})
    return seal_record(dataclasses.replace(unnamed, record_id=record_id))


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def build_record(
    evidence: StudyEvidence,
    *,
    record_type: str,
    risk_level: str,
    receipts: Sequence[JudgeReceipt],
    prior_record_id: str | None,
    resolved_judge_error_count: int,
    valid_from: datetime,
    valid_until: datetime | None,
) -> BuiltRecord:
    study = evidence.study
    record_class = _record_class(record_type, study.study_kind)
    level = RiskLevel(risk_level).value
    if not _aware(valid_from) or (valid_until is not None and not _aware(valid_until)):
        raise RegistryRecordError("valid_from and valid_until must be timezone-aware datetimes.")
    if type(resolved_judge_error_count) is not int or resolved_judge_error_count < 0:
        raise RegistryRecordError("resolved_judge_error_count must be a non-negative integer.")
    if evidence.label_set.item_set_content_hash != evidence.item_set.content_hash:
        raise RegistryRecordError("the label set belongs to another item set.")
    if evidence.risk_assignment.content_hash != study.risk_assignment_content_hash:
        raise RegistryRecordError("the risk assignment does not match the registered study.")
    if any(not isinstance(receipt, JudgeReceipt) or receipt.outcome is JudgeOutcome.ERROR for receipt in receipts):
        raise RegistryRecordError("an unresolved judge error makes the study incomplete; no record can be created.")
    own = [exposure for exposure in evidence.exposures if exposure.study_id == study.study_id]
    if not own:
        raise RegistryRecordError("the study has no recorded results exposure; register results before a record.")
    latest = max(own, key=lambda exposure: exposure.seen_at)
    if latest.unresolved_error_count != 0:
        raise RegistryRecordError("the latest results exposure has unresolved judge errors; the study is incomplete.")
    first_seen = min(exposure.seen_at for exposure in own)
    others = [e for e in evidence.exposures if e.study_id != study.study_id and e.seen_at <= first_seen]
    tuning = tuple(evidence.tuning_content_hashes)
    if not all(is_hex64(value) for value in tuning) or list(tuning) != sorted(set(tuning)):
        raise RegistryRecordError("tuning content hashes must be sorted, unique 64-hex values.")

    selected = level_receipts(evidence.risk_assignment, receipts, level)
    strat = stratum_evidence(
        evidence.item_set, evidence.risk_assignment, dict(evidence.label_set.answer_labels), selected, level
    )
    rates = stratum_rates(strat.counts, level, confidence_level=APPROVED_CONFIDENCE_LEVEL)
    counts = strat.counts
    draft = ValidationRecordView(
        record_id="",
        tenant_id=study.tenant_id,
        record_type=record_type,
        status=RecordStatus.INCONCLUSIVE.value,
        prior_record_id=prior_record_id,
        study_id=study.study_id,
        manifest_hash=study.manifest_hash,
        metric_name=study.metric_name,
        risk_level=level,
        model_binding_kind=evidence.model_binding_kind,
        model_binding_reference=evidence.model_binding_reference,
        item_set_content_hash=evidence.item_set.content_hash,
        risk_assignment_content_hash=evidence.risk_assignment.content_hash,
        label_content_hash=evidence.label_set.content_hash,
        dataset_version_id=None,
        dataset_content_hash=None,
        earlier_attempt_count=study.attempt_ordinal - 1,
        prior_tested_manifest_hashes=tuple(sorted({exposure.manifest_hash for exposure in others})),
        item_set_had_prior_results=bool(others),
        tuning_content_hashes=tuning,
        provenance_attestation=evidence.provenance_attestation,
        confidence_level=APPROVED_CONFIDENCE_LEVEL,
        false_accept_count=counts.false_accept,
        false_accept_denominator=counts.d_fa_all,
        false_accept_lower=rates.false_accept_all.lower,
        false_accept_upper=rates.false_accept_all.upper,
        false_accept_limit=FALSE_ACCEPT_LIMITS[level],
        false_accept_sensitivity_denominator=counts.d_fa_sens,
        false_accept_sensitivity_lower=rates.false_accept_sensitivity.lower,
        false_accept_sensitivity_upper=rates.false_accept_sensitivity.upper,
        false_reject_count=counts.false_reject,
        false_reject_denominator=counts.d_fr,
        false_reject_lower=rates.false_reject.lower,
        false_reject_upper=rates.false_reject.upper,
        false_reject_limit=FALSE_REJECT_LIMITS[level],
        excluded_unclear_count=counts.excluded_unclear,
        sample_answer_count=counts.bad + counts.good + counts.excluded_unclear,
        unresolved_judge_error_count=0,
        resolved_judge_error_count=resolved_judge_error_count,
        unreadable_reply_count=strat.unreadable_reply_count,
        abstention_count=strat.abstention_count,
        ambiguous_answer_count=strat.ambiguous_answer_count,
        ambiguous_verdict_count=counts.ambiguous_verdict_count,
        outcome_counts_by_label={label: dict(row) for label, row in counts.outcome_counts_by_label.items()},
        real_bad_answer_count=strat.real_bad_answer_count,
        planted_bad_answer_count=strat.planted_bad_answer_count,
        synthetic_bad_answer_count=strat.synthetic_bad_answer_count,
        valid_from=valid_from,
        valid_until=None,
        content_hash="",
        is_current_tip=True,
    )

    if rates.stage is RateStage.BREACH:
        status = RecordStatus.PILOT_REJECTED if record_class == StudyKind.PILOT.value else RecordStatus.REJECTED
        return BuiltRecord(_with_id(dataclasses.replace(draft, status=status.value)), (RATE_BREACH_FINDING,), selected)
    if record_class == StudyKind.PILOT.value:
        return BuiltRecord(
            _with_id(dataclasses.replace(draft, status=RecordStatus.PILOT_INCONCLUSIVE.value)), (PILOT_FINDING,), selected
        )
    if valid_until is None or not valid_from < valid_until <= valid_from + MAX_VALIDITY:
        return BuiltRecord(_with_id(draft), ("VALIDITY_PERIOD_INVALID",), selected)

    candidate = _with_id(dataclasses.replace(draft, status=RecordStatus.VALIDATED.value, valid_until=valid_until))
    decision = judge_validated(
        JudgeValidationRequest(study.manifest_hash, study.metric_name, level, study.tenant_id),
        evidence.manifest,
        candidate,
        EvidenceBundle(
            item_set=evidence.item_set,
            risk_assignment=evidence.risk_assignment,
            label_set=evidence.label_set,
            label_set_tenant_id=evidence.label_set_tenant_id,
            study=study,
            registrations=evidence.registrations,
            exposures=evidence.exposures,
            receipts=selected,
            dataset_content_hash=None,
        ),
        now=valid_from,
        confidence_level=APPROVED_CONFIDENCE_LEVEL,
        false_accept_limits=dict(FALSE_ACCEPT_LIMITS),
        false_reject_limit=FALSE_REJECT_LIMITS[level],
    )
    if decision.validated:
        return BuiltRecord(candidate, (), selected)
    return BuiltRecord(_with_id(draft), (decision.reason_code.value,), selected)


def build_revocation(prior: ValidationRecordView, *, valid_from: datetime) -> ValidationRecordView:
    if not _aware(valid_from):
        raise RegistryRecordError("valid_from must be a timezone-aware datetime.")
    if prior.status == RecordStatus.REVOKED.value:
        raise RegistryRecordError("a revoked record cannot be revoked again.")
    nothing: dict[str, None] = {
        name: None
        for name in (
            "study_id", "risk_assignment_content_hash", "label_content_hash", "dataset_version_id", "dataset_content_hash",
            "provenance_attestation", "confidence_level", "false_accept_count", "false_accept_denominator",
            "false_accept_lower", "false_accept_upper", "false_accept_limit", "false_accept_sensitivity_denominator",
            "false_accept_sensitivity_lower", "false_accept_sensitivity_upper", "false_reject_count",
            "false_reject_denominator", "false_reject_lower", "false_reject_upper", "false_reject_limit",
            "excluded_unclear_count", "sample_answer_count", "unresolved_judge_error_count", "resolved_judge_error_count",
            "unreadable_reply_count", "abstention_count", "ambiguous_answer_count", "ambiguous_verdict_count",
            "outcome_counts_by_label", "real_bad_answer_count", "planted_bad_answer_count", "synthetic_bad_answer_count",
            "valid_until",
        )
    }
    draft = dataclasses.replace(
        prior,
        record_type=RecordType.REVOCATION.value,
        status=RecordStatus.REVOKED.value,
        prior_record_id=prior.record_id,
        valid_from=valid_from,
        **nothing,
    )
    return _with_id(draft)


__all__ = [
    "CONFIRMATORY_STATUSES",
    "PILOT_FINDING",
    "PILOT_STATUSES",
    "RATE_BREACH_FINDING",
    "BuiltRecord",
    "RegistryRecordError",
    "StudyEvidence",
    "build_record",
    "build_revocation",
    "check_transition",
    "level_receipts",
]
