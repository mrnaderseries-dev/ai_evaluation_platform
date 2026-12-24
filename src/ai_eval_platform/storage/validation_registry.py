"""Append-only judge validation registry storage (migration 0022). See ``docs/evaluation/judge_validation_registry.md``."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import canonical_json, content_hash
from ai_eval_platform.validation.canonical import is_hex64
from ai_eval_platform.validation.derivation import (
    APPROVED_CONFIDENCE_LEVEL,
    EvidenceBundle,
    ExposureView,
    JudgeValidationDecision,
    JudgeValidationRequest,
    ManifestView,
    ModelBindingKind,
    ReasonCode,
    RecordType,
    StudyKind,
    StudyRegistration,
    StudyView,
    ValidationRecordView,
    judge_validated,
    record_content_hash,
    record_payload,
)
from ai_eval_platform.validation.item_set import ItemSet, ItemSetError, RiskAssignment, item_set_from_payload, risk_assignment_from_payload
from ai_eval_platform.validation.judge_outcomes import JudgeOutcome
from ai_eval_platform.validation.labels import LabelSet, LabelSetError, label_set_from_payload
from ai_eval_platform.validation.rates import FALSE_ACCEPT_LIMITS, FALSE_REJECT_LIMITS
from ai_eval_platform.validation.registry_records import (
    RegistryRecordError,
    StudyEvidence,
    build_record,
    build_revocation,
    check_transition,
)
from ai_eval_platform.validation.strata import JudgeReceipt, StratumEvidenceError

from .models import (
    EvaluatorManifestRecord,
    JudgeValidationExposureRecord,
    JudgeValidationItemSetRecord,
    JudgeValidationLabelSetRecord,
    JudgeValidationRegistryRecord,
    JudgeValidationStudyRecord,
    Tenant,
)

_DATETIME_FIELDS = frozenset({"valid_from", "valid_until"})
_TUPLE_FIELDS = frozenset({"prior_tested_manifest_hashes", "tuning_content_hashes"})
_VIEW_FIELDS = tuple(field.name for field in dataclasses.fields(ValidationRecordView))
_PAYLOAD_FIELDS = frozenset(_VIEW_FIELDS) - {"content_hash", "is_current_tip"}
_RECORD_COLUMNS = (
    "tenant_id", "record_type", "status", "prior_record_id", "study_id", "manifest_hash", "metric_name", "risk_level",
    "model_binding_kind", "model_binding_reference", "item_set_content_hash",
)
_BUILD_ERRORS = (RegistryRecordError, ItemSetError, LabelSetError, StratumEvidenceError, ValueError, KeyError)


class JudgeValidationRegistryError(ValueError):
    pass


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _row_hash(row: Any) -> str:
    columns = [column.name for column in row.__table__.columns if column.name != "row_hash"]
    return content_hash({name: _plain(getattr(row, name)) for name in columns})


def _seal(row: Any) -> Any:
    row.row_hash = _row_hash(row)
    return row


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _scope(statement: Any, model: Any, tenant_id: str | None, unowned: bool) -> Any:
    if (tenant_id is None) == (not unowned):
        raise ValueError("Registry reads need exactly one scope: a tenant_id or unowned=True.")
    if unowned:
        return statement.where(model.tenant_id.is_(None))
    return statement.where(model.tenant_id == tenant_id)


def _receipt_payload(receipt: JudgeReceipt) -> dict[str, Any]:
    return {
        "item_id": receipt.item_id,
        "outcome": receipt.outcome.value,
        "ambiguous_verdict_count": receipt.ambiguous_verdict_count,
    }


def _receipt(entry: Any) -> JudgeReceipt:
    if not isinstance(entry, dict) or set(entry) != {"item_id", "outcome", "ambiguous_verdict_count"}:
        raise JudgeValidationRegistryError("a stored judge receipt has an unexpected shape.")
    return JudgeReceipt(entry["item_id"], JudgeOutcome(entry["outcome"]), entry["ambiguous_verdict_count"])


class JudgeValidationRegistry:
    def __init__(self, session: Session):
        self.session = session

    def add_item_set(self, item_set: ItemSet, *, tenant_id: str, created_at: datetime) -> JudgeValidationItemSetRecord:
        self._writer_scope(tenant_id, created_at)
        if not isinstance(item_set, ItemSet):
            raise JudgeValidationRegistryError("only a verified ItemSet can be registered.")
        item_set_id = content_hash(
            {"kind": "judge_validation_item_set", "tenant_id": tenant_id, "item_set_content_hash": item_set.content_hash}
        )
        existing = self.session.get(JudgeValidationItemSetRecord, item_set_id)
        if existing is not None:
            self._item_set(existing)
            if existing.dataset_version_id != item_set.dataset_version_id:
                raise JudgeValidationRegistryError("the item set is already registered with a different provenance.")
            return existing
        row = _seal(
            JudgeValidationItemSetRecord(
                item_set_id=item_set_id,
                tenant_id=tenant_id,
                item_set_content_hash=item_set.content_hash,
                schema_version=item_set.payload()["schema_version"],
                item_payload=item_set.payload(),
                source_document_content_hashes=list(item_set.source_document_content_hashes),
                dataset_version_id=item_set.dataset_version_id,
                item_count=item_set.item_count,
                created_at=created_at,
            )
        )
        return self._insert(row)

    def add_label_set(self, label_set: object, *, tenant_id: str, created_at: datetime) -> JudgeValidationLabelSetRecord:
        self._writer_scope(tenant_id, created_at)
        if not isinstance(label_set, LabelSet):
            raise JudgeValidationRegistryError(
                "only a human LabelSet can be registered; external or model label sets are refused."
            )
        item_row = self._item_set_row(label_set.item_set, tenant_id)
        payload = label_set.payload()
        label_set_id = content_hash(
            {
                "kind": "judge_validation_label_set",
                "tenant_id": tenant_id,
                "item_set_content_hash": label_set.item_set_content_hash,
                "label_content_hash": label_set.content_hash,
            }
        )
        existing = self.session.get(JudgeValidationLabelSetRecord, label_set_id)
        if existing is not None:
            self._label_set(existing)
            return existing
        row = _seal(
            JudgeValidationLabelSetRecord(
                label_set_id=label_set_id,
                tenant_id=tenant_id,
                item_set_id=item_row.item_set_id,
                item_set_content_hash=label_set.item_set_content_hash,
                label_content_hash=label_set.content_hash,
                schema_version=payload["schema_version"],
                label_payload=payload,
                label_origin=payload["label_origin"],
                annotator_count=payload["annotator_count"],
                annotation_isolation_attested=payload["annotation_isolation_attested"],
                percent_agreement=payload["percent_agreement"],
                cohen_kappa=payload["cohen_kappa"],
                cohen_kappa_status=payload["cohen_kappa_status"],
                disagreement_count=payload["disagreement_count"],
                created_at=created_at,
            )
        )
        return self._insert(row)

    def register_study(
        self,
        *,
        tenant_id: str,
        study_kind: str,
        manifest_hash: str,
        metric_name: str,
        item_set: ItemSet,
        risk_assignment: RiskAssignment,
        model_binding_kind: str,
        model_binding_reference: str,
        tuning_content_hashes: Sequence[str],
        provenance_attestation: str,
        registered_by: str,
        registered_at: datetime,
    ) -> JudgeValidationStudyRecord:
        self._writer_scope(tenant_id, registered_at)
        if study_kind not in {kind.value for kind in StudyKind}:
            raise JudgeValidationRegistryError("study_kind must be PILOT or CONFIRMATORY.")
        if model_binding_kind not in {kind.value for kind in ModelBindingKind}:
            raise JudgeValidationRegistryError("model_binding_kind is not a known binding kind.")
        if not isinstance(model_binding_reference, str) or not model_binding_reference.strip():
            raise JudgeValidationRegistryError("model_binding_reference must be non-empty.")
        tuning = list(tuning_content_hashes)
        if not all(is_hex64(value) for value in tuning) or tuning != sorted(set(tuning)):
            raise JudgeValidationRegistryError("tuning content hashes must be sorted, unique 64-hex values.")
        if item_set.content_hash in tuning:
            raise JudgeValidationRegistryError("the item set cannot be declared as tuning data of its own study.")
        if not isinstance(provenance_attestation, str) or not provenance_attestation.strip():
            raise JudgeValidationRegistryError("a provenance attestation is required.")
        if not isinstance(registered_by, str) or not registered_by.strip():
            raise JudgeValidationRegistryError("registered_by must be non-empty.")
        if not isinstance(risk_assignment, RiskAssignment) or risk_assignment.item_set_content_hash != item_set.content_hash:
            raise JudgeValidationRegistryError("the risk assignment must belong to the item set.")
        self._manifest(manifest_hash, metric_name)
        item_row = self._item_set_row(item_set, tenant_id)
        ordinal = 1 + (
            self.session.scalar(
                select(func.count()).select_from(JudgeValidationStudyRecord).where(
                    JudgeValidationStudyRecord.item_set_id == item_row.item_set_id
                )
            )
            or 0
        )
        study_id = content_hash(
            {
                "kind": "judge_validation_study",
                "tenant_id": tenant_id,
                "item_set_id": item_row.item_set_id,
                "attempt_ordinal": ordinal,
                "manifest_hash": manifest_hash,
                "metric_name": metric_name,
                "risk_assignment_content_hash": risk_assignment.content_hash,
                "registered_at": _plain(registered_at),
            }
        )
        row = _seal(
            JudgeValidationStudyRecord(
                study_id=study_id,
                tenant_id=tenant_id,
                item_set_id=item_row.item_set_id,
                study_kind=study_kind,
                manifest_hash=manifest_hash,
                metric_name=metric_name,
                item_set_content_hash=item_set.content_hash,
                risk_assignment=risk_assignment.payload(),
                risk_assignment_content_hash=risk_assignment.content_hash,
                planned_answer_count=item_set.item_count,
                confidence_level=APPROVED_CONFIDENCE_LEVEL,
                false_accept_limits=dict(FALSE_ACCEPT_LIMITS),
                false_reject_limit=FALSE_REJECT_LIMITS["HIGH"],
                attempt_ordinal=ordinal,
                earlier_attempt_count=ordinal - 1,
                model_binding_kind=model_binding_kind,
                model_binding_reference=model_binding_reference,
                tuning_content_hashes=tuning,
                provenance_attestation=provenance_attestation,
                registered_by=registered_by,
                registered_at=registered_at,
            )
        )
        return self._insert(row)

    def record_exposure(
        self,
        *,
        study_id: str,
        tenant_id: str,
        judge_outputs_content_hash: str,
        unresolved_error_count: int,
        seen_at: datetime,
    ) -> JudgeValidationExposureRecord:
        self._writer_scope(tenant_id, seen_at)
        study = self._study_row(study_id, tenant_id)
        if not is_hex64(judge_outputs_content_hash):
            raise JudgeValidationRegistryError("judge_outputs_content_hash must be 64 lowercase hex characters.")
        if type(unresolved_error_count) is not int or unresolved_error_count < 0:
            raise JudgeValidationRegistryError("unresolved_error_count must be a non-negative integer.")
        if not _utc(seen_at) > _utc(study.registered_at):
            raise JudgeValidationRegistryError("results cannot be seen before the study was registered.")
        exposure_id = content_hash(
            {"kind": "judge_validation_exposure", "study_id": study_id, "judge_outputs_content_hash": judge_outputs_content_hash}
        )
        existing = self.session.get(JudgeValidationExposureRecord, exposure_id)
        if existing is not None:
            self._verify_row(existing)
            if existing.unresolved_error_count != unresolved_error_count:
                raise JudgeValidationRegistryError("this judge output was already recorded with a different error count.")
            return existing
        row = _seal(
            JudgeValidationExposureRecord(
                exposure_id=exposure_id,
                tenant_id=tenant_id,
                study_id=study_id,
                item_set_id=study.item_set_id,
                item_set_content_hash=study.item_set_content_hash,
                manifest_hash=study.manifest_hash,
                judge_outputs_content_hash=judge_outputs_content_hash,
                unresolved_error_count=unresolved_error_count,
                seen_at=seen_at,
            )
        )
        return self._insert(row)

    def append_record(
        self,
        *,
        study_id: str,
        tenant_id: str,
        record_type: str,
        risk_level: str,
        label_set_id: str,
        receipts: Sequence[JudgeReceipt],
        resolved_judge_error_count: int,
        valid_from: datetime,
        valid_until: datetime | None,
        recorded_by: str,
        created_at: datetime,
        reason: str | None = None,
    ) -> ValidationRecordView:
        self._writer_scope(tenant_id, created_at)
        if record_type == RecordType.REVOCATION.value:
            raise JudgeValidationRegistryError("use revoke() for a revocation.")
        if record_type == RecordType.CORRECTION.value and not (isinstance(reason, str) and reason.strip()):
            raise JudgeValidationRegistryError("a correction needs a non-empty reason.")
        if not isinstance(recorded_by, str) or not recorded_by.strip():
            raise JudgeValidationRegistryError("recorded_by must be non-empty.")
        study_row = self._study_row(study_id, tenant_id)
        label_row = self.session.get(JudgeValidationLabelSetRecord, label_set_id)
        if label_row is None or label_row.tenant_id != tenant_id or label_row.item_set_id != study_row.item_set_id:
            raise JudgeValidationRegistryError("the label set is not registered for this study's item set and tenant.")
        evidence = self._study_evidence(study_row, label_row)
        tip = self.current_tip(
            manifest_hash=study_row.manifest_hash, metric_name=study_row.metric_name, risk_level=risk_level, tenant_id=tenant_id
        )
        arguments = dict(
            record_type=record_type,
            risk_level=risk_level,
            receipts=tuple(receipts),
            resolved_judge_error_count=resolved_judge_error_count,
            valid_from=valid_from,
            valid_until=valid_until,
        )
        try:
            if tip is not None and tip.study_id == study_id and tip.record_type == record_type:
                replay = build_record(evidence, prior_record_id=tip.prior_record_id, **arguments)
                if replay.record.record_id == tip.record_id:
                    return tip
            check_transition(
                tip,
                record_type,
                study_row.study_kind,
                item_set_content_hash=study_row.item_set_content_hash,
                label_content_hash=label_row.label_content_hash,
            )
            built = build_record(evidence, prior_record_id=tip.record_id if tip is not None else None, **arguments)
        except _BUILD_ERRORS as exc:
            raise JudgeValidationRegistryError(f"the record cannot be built: {exc}") from exc
        own_outputs = sorted(
            exposure.judge_outputs_content_hash
            for exposure in self._exposure_rows(study_row.item_set_id, tenant_id)
            if exposure.study_id == study_id
        )
        evidence_payload = {
            "label_set_id": label_set_id,
            "receipts": [_receipt_payload(receipt) for receipt in built.receipts],
            "eligibility_findings": list(built.eligibility_findings),
            "judge_outputs_content_hashes": own_outputs,
        }
        self._store(built.record, study_row.item_set_id, label_set_id, evidence_payload, reason, recorded_by, created_at)
        return built.record

    def revoke(self, *, record_id: str, tenant_id: str, reason: str, recorded_by: str, created_at: datetime) -> ValidationRecordView:
        self._writer_scope(tenant_id, created_at)
        if not isinstance(reason, str) or not reason.strip():
            raise JudgeValidationRegistryError("a revocation needs a non-empty reason.")
        if not isinstance(recorded_by, str) or not recorded_by.strip():
            raise JudgeValidationRegistryError("recorded_by must be non-empty.")
        row = self.session.get(JudgeValidationRegistryRecord, record_id)
        if row is None or row.tenant_id != tenant_id:
            raise JudgeValidationRegistryError("the record does not exist in this tenant scope.")
        prior = self._view(row)
        if not prior.is_current_tip:
            raise JudgeValidationRegistryError("only the current tip can be revoked.")
        try:
            revocation = build_revocation(prior, valid_from=created_at)
        except RegistryRecordError as exc:
            raise JudgeValidationRegistryError(str(exc)) from exc
        evidence_payload = {"label_set_id": None, "receipts": [], "eligibility_findings": [], "judge_outputs_content_hashes": []}
        self._store(revocation, row.item_set_id, None, evidence_payload, reason, recorded_by, created_at)
        return revocation

    def study_inputs(self, study_id: str, *, tenant_id: str) -> tuple[ItemSet, RiskAssignment]:
        study_row = self._study_row(study_id, tenant_id)
        item_row = self.session.get(JudgeValidationItemSetRecord, study_row.item_set_id)
        if item_row is None or item_row.tenant_id != tenant_id:
            raise JudgeValidationRegistryError("the study refers to a missing or foreign item set.")
        item_set = self._item_set(item_row)
        return item_set, risk_assignment_from_payload(item_set, study_row.risk_assignment)

    def current_tip(
        self,
        *,
        manifest_hash: str,
        metric_name: str,
        risk_level: str,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> ValidationRecordView | None:
        statement = _scope(select(JudgeValidationRegistryRecord), JudgeValidationRegistryRecord, tenant_id, unowned).where(
            JudgeValidationRegistryRecord.manifest_hash == manifest_hash,
            JudgeValidationRegistryRecord.metric_name == metric_name,
            JudgeValidationRegistryRecord.risk_level == risk_level,
        )
        rows = list(self.session.scalars(statement))
        if not rows:
            return None
        by_id = {row.validation_record_id: row for row in rows}
        successors = {row.prior_record_id for row in rows if row.prior_record_id is not None}
        tips = [row for row in rows if row.validation_record_id not in successors]
        roots = [row for row in rows if row.prior_record_id is None]
        if len(tips) != 1 or len(roots) != 1 or len(successors) != len(rows) - 1:
            raise JudgeValidationRegistryError("the validation record chain for this identity is not a single line.")
        cursor = tips[0]
        seen = 0
        while cursor is not None:
            self._view(cursor)
            seen += 1
            cursor = by_id.get(cursor.prior_record_id) if cursor.prior_record_id is not None else None
        if seen != len(rows):
            raise JudgeValidationRegistryError("the validation record chain for this identity is broken.")
        return self._view(tips[0])

    def resolve(self, request: JudgeValidationRequest, *, now: datetime) -> JudgeValidationDecision:
        names = (request.manifest_hash, request.metric_name, request.risk_level)
        try:
            tip = self.current_tip(
                manifest_hash=request.manifest_hash,
                metric_name=request.metric_name,
                risk_level=request.risk_level,
                tenant_id=request.tenant_id,
                unowned=request.tenant_id is None,
            )
            if tip is None:
                return JudgeValidationDecision(False, ReasonCode.RECORD_MISSING, None, None, *names)
            manifest_row = self.session.get(EvaluatorManifestRecord, tip.manifest_hash)
            manifest = None
            if manifest_row is not None:
                manifest = ManifestView(
                    manifest_hash=manifest_row.manifest_hash,
                    canonical_payload=canonical_json(manifest_row.payload),
                    model_binding_kind=tip.model_binding_kind,
                    model_binding_reference=tip.model_binding_reference,
                )
            evidence = None
            if tip.record_type != RecordType.REVOCATION.value:
                row = self.session.get(JudgeValidationRegistryRecord, tip.record_id)
                study_row = self._study_row(tip.study_id, tip.tenant_id)
                label_row = self.session.get(JudgeValidationLabelSetRecord, row.label_set_id)
                if label_row is None:
                    raise JudgeValidationRegistryError("the cited label set is missing.")
                base = self._study_evidence(study_row, label_row)
                evidence = EvidenceBundle(
                    item_set=base.item_set,
                    risk_assignment=base.risk_assignment,
                    label_set=base.label_set,
                    label_set_tenant_id=base.label_set_tenant_id,
                    study=base.study,
                    registrations=base.registrations,
                    exposures=base.exposures,
                    receipts=tuple(_receipt(entry) for entry in row.evidence_payload.get("receipts", ())),
                    dataset_content_hash=None,
                )
        except (JudgeValidationRegistryError, ItemSetError, LabelSetError, StratumEvidenceError, ValueError, KeyError):
            return JudgeValidationDecision(False, ReasonCode.RECORD_CONTENT_HASH_MISMATCH, None, None, *names)
        return judge_validated(
            request,
            manifest,
            tip,
            evidence,
            now=now,
            confidence_level=APPROVED_CONFIDENCE_LEVEL,
            false_accept_limits=dict(FALSE_ACCEPT_LIMITS),
            false_reject_limit=FALSE_REJECT_LIMITS.get(request.risk_level, FALSE_REJECT_LIMITS["HIGH"]),
        )

    def _writer_scope(self, tenant_id: object, moment: object) -> None:
        if not isinstance(tenant_id, str) or not tenant_id:
            raise JudgeValidationRegistryError("registry writes need an explicit tenant; unowned writes are refused.")
        if self.session.get(Tenant, tenant_id) is None:
            raise JudgeValidationRegistryError("the tenant does not exist.")
        if not _aware(moment):
            raise JudgeValidationRegistryError("registry timestamps must be timezone-aware.")

    def _manifest(self, manifest_hash: str, metric_name: str) -> EvaluatorManifestRecord:
        row = self.session.get(EvaluatorManifestRecord, manifest_hash)
        if row is None:
            raise JudgeValidationRegistryError("the evaluator manifest is not persisted.")
        if content_hash(row.payload) != manifest_hash or row.payload.get("metric_name") != metric_name:
            raise JudgeValidationRegistryError("the evaluator manifest does not match its hash or metric name.")
        return row

    def _insert(self, row: Any) -> Any:
        try:
            with self.session.begin_nested():
                self.session.add(row)
                self.session.flush()
        except IntegrityError as exc:
            raise JudgeValidationRegistryError("a database constraint refused the registry row.") from exc
        return row

    def _verify_row(self, row: Any) -> Any:
        if _row_hash(row) != row.row_hash:
            raise JudgeValidationRegistryError(f"a stored {row.__tablename__} row does not match its row hash.")
        return row

    def _item_set(self, row: JudgeValidationItemSetRecord) -> ItemSet:
        self._verify_row(row)
        item_set = item_set_from_payload(row.item_payload)
        if row.dataset_version_id is not None:
            item_set = dataclasses.replace(item_set, dataset_version_id=row.dataset_version_id)
        if (
            item_set.content_hash != row.item_set_content_hash
            or list(item_set.source_document_content_hashes) != list(row.source_document_content_hashes)
            or item_set.item_count != row.item_count
        ):
            raise JudgeValidationRegistryError("a stored item set does not match its content hash.")
        return item_set

    def _item_set_row(self, item_set: ItemSet, tenant_id: str) -> JudgeValidationItemSetRecord:
        item_set_id = content_hash(
            {"kind": "judge_validation_item_set", "tenant_id": tenant_id, "item_set_content_hash": item_set.content_hash}
        )
        row = self.session.get(JudgeValidationItemSetRecord, item_set_id)
        if row is None or row.tenant_id != tenant_id:
            raise JudgeValidationRegistryError("the item set is not registered for this tenant.")
        self._item_set(row)
        return row

    def _label_set(self, row: JudgeValidationLabelSetRecord) -> LabelSet:
        self._verify_row(row)
        item_row = self.session.get(JudgeValidationItemSetRecord, row.item_set_id)
        if item_row is None or item_row.tenant_id != row.tenant_id:
            raise JudgeValidationRegistryError("a stored label set refers to a missing or foreign item set.")
        label_set = label_set_from_payload(self._item_set(item_row), row.label_payload)
        payload = label_set.payload()
        if (
            label_set.content_hash != row.label_content_hash
            or label_set.item_set_content_hash != row.item_set_content_hash
            or payload["label_origin"] != row.label_origin
            or payload["annotator_count"] != row.annotator_count
            or payload["cohen_kappa_status"] != row.cohen_kappa_status
        ):
            raise JudgeValidationRegistryError("a stored label set does not match its content hash.")
        return label_set

    def _study_row(self, study_id: str | None, tenant_id: str | None) -> JudgeValidationStudyRecord:
        row = self.session.get(JudgeValidationStudyRecord, study_id) if study_id is not None else None
        if row is None or row.tenant_id != tenant_id:
            raise JudgeValidationRegistryError("the study does not exist in this tenant scope.")
        return self._verify_row(row)

    def _study_rows(self, item_set_id: str, tenant_id: str | None) -> list[JudgeValidationStudyRecord]:
        statement = select(JudgeValidationStudyRecord).where(
            JudgeValidationStudyRecord.item_set_id == item_set_id,
            JudgeValidationStudyRecord.tenant_id.is_(None) if tenant_id is None else JudgeValidationStudyRecord.tenant_id == tenant_id,
        )
        return [self._verify_row(row) for row in self.session.scalars(statement)]

    def _exposure_rows(self, item_set_id: str, tenant_id: str | None) -> list[JudgeValidationExposureRecord]:
        statement = select(JudgeValidationExposureRecord).where(
            JudgeValidationExposureRecord.item_set_id == item_set_id,
            JudgeValidationExposureRecord.tenant_id.is_(None) if tenant_id is None else JudgeValidationExposureRecord.tenant_id == tenant_id,
        )
        return [self._verify_row(row) for row in self.session.scalars(statement)]

    def _study_evidence(self, study_row: JudgeValidationStudyRecord, label_row: JudgeValidationLabelSetRecord) -> StudyEvidence:
        item_row = self.session.get(JudgeValidationItemSetRecord, study_row.item_set_id)
        if item_row is None or item_row.tenant_id != study_row.tenant_id:
            raise JudgeValidationRegistryError("the study refers to a missing or foreign item set.")
        item_set = self._item_set(item_row)
        risk = risk_assignment_from_payload(item_set, study_row.risk_assignment)
        if risk.content_hash != study_row.risk_assignment_content_hash or item_set.content_hash != study_row.item_set_content_hash:
            raise JudgeValidationRegistryError("the stored study does not match its item set or risk assignment.")
        label_set = self._label_set(label_row)
        study = StudyView(
            study_id=study_row.study_id,
            tenant_id=study_row.tenant_id,
            study_kind=study_row.study_kind,
            manifest_hash=study_row.manifest_hash,
            metric_name=study_row.metric_name,
            item_set_content_hash=study_row.item_set_content_hash,
            risk_assignment_content_hash=study_row.risk_assignment_content_hash,
            planned_answer_count=study_row.planned_answer_count,
            confidence_level=study_row.confidence_level,
            false_accept_limits=tuple(sorted(study_row.false_accept_limits.items())),
            false_reject_limit=study_row.false_reject_limit,
            attempt_ordinal=study_row.attempt_ordinal,
            registered_at=_utc(study_row.registered_at),
        )
        manifest_row = self._manifest(study_row.manifest_hash, study_row.metric_name)
        return StudyEvidence(
            study=study,
            model_binding_kind=study_row.model_binding_kind,
            model_binding_reference=study_row.model_binding_reference,
            tuning_content_hashes=tuple(study_row.tuning_content_hashes),
            provenance_attestation=study_row.provenance_attestation,
            item_set=item_set,
            risk_assignment=risk,
            label_set=label_set,
            label_set_tenant_id=label_row.tenant_id,
            registrations=tuple(
                StudyRegistration(row.study_id, row.attempt_ordinal) for row in self._study_rows(study_row.item_set_id, study_row.tenant_id)
            ),
            exposures=tuple(
                ExposureView(row.study_id, row.manifest_hash, row.item_set_content_hash, _utc(row.seen_at), row.unresolved_error_count)
                for row in self._exposure_rows(study_row.item_set_id, study_row.tenant_id)
            ),
            manifest=ManifestView(
                manifest_hash=manifest_row.manifest_hash,
                canonical_payload=canonical_json(manifest_row.payload),
                model_binding_kind=study_row.model_binding_kind,
                model_binding_reference=study_row.model_binding_reference,
            ),
        )

    def _store(
        self,
        view: ValidationRecordView,
        item_set_id: str,
        label_set_id: str | None,
        evidence_payload: dict[str, Any],
        reason: str | None,
        recorded_by: str,
        created_at: datetime,
    ) -> JudgeValidationRegistryRecord:
        row = _seal(
            JudgeValidationRegistryRecord(
                validation_record_id=view.record_id,
                tenant_id=view.tenant_id,
                record_type=view.record_type,
                status=view.status,
                prior_record_id=view.prior_record_id,
                study_id=view.study_id,
                label_set_id=label_set_id,
                item_set_id=item_set_id,
                manifest_hash=view.manifest_hash,
                metric_name=view.metric_name,
                risk_level=view.risk_level,
                model_binding_kind=view.model_binding_kind,
                model_binding_reference=view.model_binding_reference,
                item_set_content_hash=view.item_set_content_hash,
                valid_from=view.valid_from,
                valid_until=view.valid_until,
                record_payload=record_payload(view),
                evidence_payload=evidence_payload,
                reason=reason,
                recorded_by=recorded_by,
                content_hash=view.content_hash,
                created_at=created_at,
            )
        )
        return self._insert(row)

    def _view(self, row: JudgeValidationRegistryRecord) -> ValidationRecordView:
        self._verify_row(row)
        payload = row.record_payload
        if not isinstance(payload, dict) or set(payload) != _PAYLOAD_FIELDS:
            raise JudgeValidationRegistryError("a stored validation record payload has unexpected fields.")
        values: dict[str, Any] = {}
        for name in _PAYLOAD_FIELDS:
            value = payload[name]
            if name in _DATETIME_FIELDS and value is not None:
                value = datetime.fromisoformat(value)
            elif name in _TUPLE_FIELDS:
                value = tuple(value)
            values[name] = value
        has_successor = self.session.scalar(
            select(func.count()).select_from(JudgeValidationRegistryRecord).where(
                JudgeValidationRegistryRecord.prior_record_id == row.validation_record_id
            )
        )
        view = ValidationRecordView(**values, content_hash=row.content_hash, is_current_tip=not has_successor)
        if record_content_hash(view) != row.content_hash or view.record_id != row.validation_record_id:
            raise JudgeValidationRegistryError("a stored validation record does not match its content hash.")
        if any(getattr(view, name) != getattr(row, name) for name in _RECORD_COLUMNS):
            raise JudgeValidationRegistryError("a stored validation record column contradicts its payload.")
        if _utc(row.valid_from) != view.valid_from or _utc(row.valid_until) != view.valid_until:
            raise JudgeValidationRegistryError("a stored validation record period contradicts its payload.")
        return view


__all__ = ["JudgeValidationRegistry", "JudgeValidationRegistryError"]
