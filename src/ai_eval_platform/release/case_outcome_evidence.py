"""Decision semantics 4.0.0 case outcome evidence: derived at snapshot time, persisted with the bundle, verified on decision entry.

See ``docs/cases/case_outcomes.md`` (Release evidence) and ``docs/reports/R10_semantics_4_slice2.md``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.cases.classification import CaseClassificationError, parse_case_classification
from ai_eval_platform.cases.evidence import (
    CASE_EVIDENCE_MAPPING_VERSION,
    AgentRunRecord,
    CaseEvidenceError,
    ResultRecord,
    map_case_evidence,
)
from ai_eval_platform.cases.outcomes import CaseEvidence, CaseOutcomeResult, derive_case_outcome
from ai_eval_platform.datasets.lifecycle import verify_finalized
from ai_eval_platform.evaluation.manifest import EVALUATOR_SET_METRICS_KEY, content_hash
from ai_eval_platform.evaluation.metric_semantics import CASE_OUTCOME_EVIDENCE_METRICS
from ai_eval_platform.policy.engine import CASE_RISK_LEVELS, CaseOutcomeRecord, DatasetClassificationCounts
from ai_eval_platform.storage.models import EvaluationRun, PersistedCaseOutcome, Run
from ai_eval_platform.storage.repositories import (
    CaseOutcomeIntegrityError,
    CaseOutcomeRepository,
    EvaluationCaseRepository,
    EvaluationResultRepository,
)
from ai_eval_platform.storage.validation_registry import JudgeValidationRegistry
from ai_eval_platform.validation.derivation import JudgeValidationDecision, JudgeValidationRequest, ReasonCode

CONTEXT_KEY = "case_outcome_evidence"
CONTEXT_HASH_KEY = "case_outcome_evidence_hash"
DETAILS_KEY = "case_outcome_evidence"
EVIDENCE_VERSION = "case-outcome-evidence/1"
(JUDGE_METRIC,) = tuple(CASE_OUTCOME_EVIDENCE_METRICS)
PROOF_FIELDS = (
    "manifest_hash",
    "metric_name",
    "risk_level",
    "judge_validated",
    "reason_code",
    "record_id",
    "record_content_hash",
    "resolved_at",
    "tenant_id",
)
_HEX = frozenset("0123456789abcdef")


class CaseOutcomeEvidenceError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def _hex64(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _utc_text(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class CaseOutcomeDraft:
    evaluation_run_id: str
    case_id: str
    dataset_version_id: str
    risk: str
    result: CaseOutcomeResult
    judge: JudgeValidationDecision | None
    details: dict[str, Any]


@dataclass(frozen=True)
class CaseOutcomeAssembly:
    drafts: tuple[CaseOutcomeDraft, ...]
    resolved_at: datetime
    tenant_id: str | None
    dataset_classification: tuple[DatasetClassificationCounts, ...]

    def _proof(self, judge: JudgeValidationDecision | None) -> dict[str, Any] | None:
        if judge is None:
            return None
        return {
            "manifest_hash": judge.manifest_hash,
            "metric_name": judge.metric_name,
            "risk_level": judge.risk_level,
            "judge_validated": judge.validated,
            "reason_code": judge.reason_code.value,
            "record_id": judge.record_id,
            "record_content_hash": judge.record_content_hash,
            "resolved_at": _utc_text(self.resolved_at),
            "tenant_id": self.tenant_id,
        }

    def case_payloads(self) -> list[dict[str, Any]]:
        return [
            _case_payload(
                evaluation_run_id=draft.evaluation_run_id,
                case_id=draft.case_id,
                dataset_version_id=draft.dataset_version_id,
                risk=draft.risk,
                version=draft.result.version,
                outcome=draft.result.outcome.value,
                rule=draft.result.rule.value,
                reason_codes=[code.value for code in draft.result.reason_codes],
                details=draft.details,
                judge=self._proof(draft.judge),
            )
            for draft in self.drafts
        ]

    def context_payload(self) -> dict[str, Any]:
        return _context_payload(
            resolved_at=_utc_text(self.resolved_at),
            tenant_id=self.tenant_id,
            classification=self.dataset_classification,
            cases=self.case_payloads(),
        )

    @property
    def digest(self) -> str:
        return _digest(_utc_text(self.resolved_at), self.tenant_id, self.dataset_classification, self.case_payloads())


def _case_payload(**values: Any) -> dict[str, Any]:
    return {
        "evaluation_run_id": values["evaluation_run_id"],
        "case_id": values["case_id"],
        "dataset_version_id": values["dataset_version_id"],
        "risk": values["risk"],
        "case_outcome_version": values["version"],
        "outcome": values["outcome"],
        "outcome_rule": values["rule"],
        "reason_codes": list(values["reason_codes"]),
        "details": values["details"],
        "judge": values["judge"],
    }


def _sorted_cases(cases: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(cases, key=lambda item: (item["dataset_version_id"], item["case_id"], item["evaluation_run_id"]))


def _classification_payload(classification: Iterable[DatasetClassificationCounts]) -> list[dict[str, Any]]:
    return [item.model_dump(mode="json") for item in sorted(classification, key=lambda item: item.dataset_version_id)]


def _judge_proofs(cases: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    unique = {content_hash(case["judge"]): case["judge"] for case in cases if case["judge"] is not None}
    return [unique[key] for key in sorted(unique)]


def _digest(resolved_at: str, tenant_id: str | None, classification: Iterable[DatasetClassificationCounts], cases: list[dict[str, Any]]) -> str:
    return content_hash(
        {
            "version": EVIDENCE_VERSION,
            "resolved_at": resolved_at,
            "tenant_id": tenant_id,
            "dataset_classification": _classification_payload(classification),
            "cases": _sorted_cases(cases),
        }
    )


def _context_payload(*, resolved_at: str, tenant_id: str | None, classification: Iterable[DatasetClassificationCounts], cases: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "version": EVIDENCE_VERSION,
        "resolved_at": resolved_at,
        "tenant_id": tenant_id,
        "dataset_classification": _classification_payload(classification),
        "case_count": len(cases),
        "judge_proofs": _judge_proofs(cases),
    }


def _evidence_details(evidence: CaseEvidence, agent_run_id: str, result: CaseOutcomeResult) -> dict[str, Any]:
    classification = evidence.classification
    return {
        "mapping_version": CASE_EVIDENCE_MAPPING_VERSION,
        "agent_run_id": agent_run_id,
        "judgment": result.judgment.value,
        "evidence": {
            "risk": classification.risk.value,
            "reference_available": classification.reference_available,
            "derivable": classification.derivable,
            "review_requirement": classification.review_requirement.value,
            "agent_execution": evidence.agent_execution.value,
            "measurement_status": evidence.measurement_status.value,
            "judgment_required": evidence.judgment_required,
            "judge_validated": evidence.judge_validated,
            "claim_verdicts": [verdict.value for verdict in evidence.claim_verdicts],
            "context_evidence": evidence.context_evidence.value,
            "verification_status": evidence.verification_status.value,
            "review_status": evidence.review_status.value,
            "reviewer_available": evidence.reviewer_available,
        },
    }


def _resolve_judge(
    registry: JudgeValidationRegistry,
    *,
    manifest_hash: str,
    risk: str,
    tenant_id: str | None,
    now: datetime,
) -> JudgeValidationDecision:
    request = JudgeValidationRequest(manifest_hash=manifest_hash, metric_name=JUDGE_METRIC, risk_level=risk, tenant_id=tenant_id)
    decision = registry.resolve(request, now=now)
    proven = (
        decision.validated is True
        and decision.reason_code is ReasonCode.VALIDATED
        and isinstance(decision.record_id, str)
        and bool(decision.record_id)
        and _hex64(decision.record_content_hash)
    )
    if decision.validated and not proven:
        return JudgeValidationDecision(False, ReasonCode.RECORD_INVALID, None, None, manifest_hash, JUDGE_METRIC, risk)
    return decision


def _judge_manifest_hash(judge_rows: list[Any], run: EvaluationRun, case_id: str) -> str | None:
    composition = (run.metrics or {}).get(EVALUATOR_SET_METRICS_KEY) if isinstance(run.metrics, Mapping) else None
    declared = composition.get(JUDGE_METRIC) if isinstance(composition, Mapping) else None
    observed = {row.evaluator_manifest_hash for row in judge_rows}
    if len(observed) > 1 or (declared is not None and observed and observed != {declared}):
        raise CaseOutcomeEvidenceError(
            f"Case '{case_id}' in run '{run.evaluation_run_id}' has {JUDGE_METRIC} results from a judge other than the "
            "one its evaluator set declares.",
            code="case_outcomes.judge_identity",
        )
    candidate = next(iter(observed)) if observed else declared
    return candidate if _hex64(candidate) else None


def assemble_case_outcomes(
    session: Session,
    *,
    selected_dataset_version_ids: Iterable[str],
    evaluation_run_ids: Iterable[str],
    candidate_version_id: str,
    tenant_id: str | None,
    now: datetime,
) -> CaseOutcomeAssembly:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise CaseOutcomeEvidenceError("Case outcomes need a timezone-aware resolution time.", code="case_outcomes.clock")
    runs_by_dataset: dict[str, list[EvaluationRun]] = defaultdict(list)
    for evaluation_run_id in sorted(set(evaluation_run_ids)):
        run = session.get(EvaluationRun, evaluation_run_id)
        if run is None:
            raise CaseOutcomeEvidenceError(f"Evaluation run '{evaluation_run_id}' does not exist.", code="case_outcomes.candidate_runs")
        if run.agent_version_id == candidate_version_id and run.dataset_version_id is not None:
            runs_by_dataset[run.dataset_version_id].append(run)

    registry = JudgeValidationRegistry(session)
    results = EvaluationResultRepository(session)
    drafts: list[CaseOutcomeDraft] = []
    classification: list[DatasetClassificationCounts] = []
    for dataset_version_id in sorted(set(selected_dataset_version_ids)):
        candidate_runs = runs_by_dataset.get(dataset_version_id, [])
        if len(candidate_runs) != 1:
            raise CaseOutcomeEvidenceError(
                f"Dataset version '{dataset_version_id}' has {len(candidate_runs)} candidate evaluation runs; exactly one is required.",
                code="case_outcomes.candidate_runs",
            )
        run = candidate_runs[0]
        try:
            verify_finalized(session, dataset_version_id)
        except Exception as exc:
            raise CaseOutcomeEvidenceError(str(exc), code="case_outcomes.dataset_verified") from exc

        rows_by_case: dict[str, dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))
        for row in results.list_for_run(run.evaluation_run_id):
            if row.case_id is not None and row.metric_name:
                rows_by_case[row.case_id][row.metric_name].append(row)

        declared = {risk: 0 for risk in CASE_RISK_LEVELS}
        unclassified = 0
        for case in sorted(EvaluationCaseRepository(session).list_for_dataset(dataset_version_id), key=lambda item: item.case_id):
            try:
                case_classification = parse_case_classification(case.metadata_json)
            except CaseClassificationError as exc:
                raise CaseOutcomeEvidenceError(
                    f"Case '{case.case_id}' has a malformed case_classification: {exc}", code="case_outcomes.classification_valid"
                ) from exc
            if case_classification is None:
                unclassified += 1
                continue
            risk = case_classification.risk.value
            declared[risk] += 1
            metric_rows = rows_by_case.get(case.case_id, {})
            agent_run_ids = {row.run_id for rows in metric_rows.values() for row in rows}
            if len(agent_run_ids) != 1:
                raise CaseOutcomeEvidenceError(
                    f"Case '{case.case_id}' in run '{run.evaluation_run_id}' has results from {len(agent_run_ids)} agent runs; exactly one is required.",
                    code="case_outcomes.case_results",
                )
            agent_run_id = next(iter(agent_run_ids))
            agent_run = session.get(Run, agent_run_id)
            if agent_run is None:
                raise CaseOutcomeEvidenceError(
                    f"Agent run '{agent_run_id}' of case '{case.case_id}' does not exist.", code="case_outcomes.case_results"
                )
            mapped_results = {
                metric: ResultRecord(rows[0].passed, rows[0].metrics) if len(rows) == 1 else None
                for metric, rows in metric_rows.items()
            }
            try:
                evidence = map_case_evidence(
                    case_metadata=case.metadata_json,
                    run=AgentRunRecord(agent_run.status, agent_run.error_type, agent_run.final_answer),
                    evaluation_run_metrics=run.metrics,
                    results=mapped_results,
                )
            except CaseEvidenceError as exc:
                raise CaseOutcomeEvidenceError(
                    f"Case '{case.case_id}' could not be described: {exc}", code="case_outcomes.case_results"
                ) from exc

            judge = None
            if evidence.judgment_required or evidence.claim_verdicts:
                manifest_hash = _judge_manifest_hash(metric_rows.get(JUDGE_METRIC, []), run, case.case_id)
                if manifest_hash is not None:
                    judge = _resolve_judge(registry, manifest_hash=manifest_hash, risk=risk, tenant_id=tenant_id, now=now)
                    evidence = replace(evidence, judge_validated=judge.validated)
            result = derive_case_outcome(evidence)
            drafts.append(
                CaseOutcomeDraft(
                    evaluation_run_id=run.evaluation_run_id,
                    case_id=case.case_id,
                    dataset_version_id=dataset_version_id,
                    risk=risk,
                    result=result,
                    judge=judge,
                    details=_evidence_details(evidence, agent_run_id, result),
                )
            )
        classification.append(
            DatasetClassificationCounts(
                dataset_version_id=dataset_version_id,
                declared_high=declared["HIGH"],
                declared_medium=declared["MEDIUM"],
                declared_low=declared["LOW"],
                unclassified_cases=unclassified,
            )
        )
    return CaseOutcomeAssembly(
        drafts=tuple(drafts),
        resolved_at=now,
        tenant_id=tenant_id,
        dataset_classification=tuple(classification),
    )


def persist_case_outcomes(session: Session, assembly: CaseOutcomeAssembly, *, evidence_bundle_id: str) -> list[PersistedCaseOutcome]:
    repository = CaseOutcomeRepository(session)
    written = []
    for draft in assembly.drafts:
        written.append(
            repository.record(
                evidence_bundle_id=evidence_bundle_id,
                evaluation_run_id=draft.evaluation_run_id,
                case_id=draft.case_id,
                risk=draft.risk,
                result=draft.result,
                judge=draft.judge,
                judge_resolved_at=assembly.resolved_at if draft.judge is not None else None,
                judge_tenant_id=assembly.tenant_id if draft.judge is not None else None,
                details=draft.details,
                computed_at=assembly.resolved_at,
            )
        )
    return written


def _row_proof(row: PersistedCaseOutcome) -> dict[str, Any] | None:
    if row.judge_manifest_hash is None:
        return None
    return {
        "manifest_hash": row.judge_manifest_hash,
        "metric_name": row.judge_metric_name,
        "risk_level": row.judge_risk_level,
        "judge_validated": bool(row.judge_validated),
        "reason_code": row.judge_reason_code,
        "record_id": row.judge_record_id,
        "record_content_hash": row.judge_record_content_hash,
        "resolved_at": _utc_text(row.judge_resolved_at),
        "tenant_id": row.judge_tenant_id,
    }


def _row_payload(row: PersistedCaseOutcome) -> dict[str, Any]:
    return _case_payload(
        evaluation_run_id=row.evaluation_run_id,
        case_id=row.case_id,
        dataset_version_id=row.dataset_version_id,
        risk=row.risk,
        version=row.case_outcome_version,
        outcome=row.outcome,
        rule=row.outcome_rule,
        reason_codes=list(row.reason_codes or ()),
        details=row.details,
        judge=_row_proof(row),
    )


@dataclass(frozen=True)
class VerifiedCaseOutcomes:
    records: tuple[CaseOutcomeRecord, ...]
    dataset_classification: tuple[DatasetClassificationCounts, ...]
    evidence_hash: str
    context: dict[str, Any]
    cases: tuple[dict[str, Any], ...]

    def decision_details(self) -> dict[str, Any]:
        return {
            "evidence_hash": self.evidence_hash,
            "version": self.context["version"],
            "resolved_at": self.context["resolved_at"],
            "tenant_id": self.context["tenant_id"],
            "dataset_classification": self.context["dataset_classification"],
            "judge_proofs": self.context["judge_proofs"],
            "cases": list(self.cases),
        }


def _refuse(message: str, code: str = "case_outcomes.evidence_verified") -> CaseOutcomeEvidenceError:
    return CaseOutcomeEvidenceError(message, code=code)


def verify_case_outcome_evidence(session: Session, *, snapshot: Any, evidence_bundle_id: str, bundle_tenant_id: str | None) -> VerifiedCaseOutcomes:
    context = dict(snapshot.context or {})
    payload = context.get(CONTEXT_KEY)
    expected = context.get(CONTEXT_HASH_KEY)
    if not isinstance(payload, Mapping) or not _hex64(expected):
        raise _refuse("The evidence bundle carries no case outcome evidence.", "case_outcomes.evidence_present")
    if payload.get("version") != EVIDENCE_VERSION or payload.get("tenant_id") != bundle_tenant_id:
        raise _refuse("The bundle's case outcome evidence has another version or tenant scope.")
    try:
        classification = tuple(DatasetClassificationCounts.model_validate(item) for item in payload.get("dataset_classification") or ())
    except ValueError as exc:
        raise _refuse(f"The bundle's dataset classification counts are not valid: {exc}") from exc
    resolved_at = payload.get("resolved_at")
    if not isinstance(resolved_at, str):
        raise _refuse("The bundle's case outcome evidence has no resolution time.")

    try:
        rows = CaseOutcomeRepository(session).list_for_bundle(
            evidence_bundle_id, tenant_id=bundle_tenant_id, unowned=bundle_tenant_id is None
        )
    except CaseOutcomeIntegrityError as exc:
        raise _refuse(str(exc), "case_outcomes.persisted") from exc
    latest: dict[tuple[str, str], PersistedCaseOutcome] = {}
    for row in rows:
        key = (row.evaluation_run_id, row.case_id)
        if key not in latest or row.revision > latest[key].revision:
            latest[key] = row
    current = sorted(latest.values(), key=lambda row: (row.dataset_version_id, row.case_id, row.evaluation_run_id))
    payloads = [_row_payload(row) for row in current]
    if _digest(resolved_at, bundle_tenant_id, classification, payloads) != expected:
        raise _refuse("The persisted case outcome rows do not match the digest recorded in the evidence bundle.")
    if dict(payload) != _context_payload(resolved_at=resolved_at, tenant_id=bundle_tenant_id, classification=classification, cases=payloads):
        raise _refuse("The bundle's case outcome summary does not match its persisted rows.")
    for row in current:
        if row.computed_at is None or _utc_text(row.computed_at) != resolved_at:
            raise _refuse(f"Case outcome '{row.case_outcome_id}' was not computed at the bundle's resolution time.")

    for item in classification:
        try:
            verify_finalized(session, item.dataset_version_id)
        except Exception as exc:
            raise _refuse(str(exc), "case_outcomes.dataset_verified") from exc
        per_risk = {risk: 0 for risk in CASE_RISK_LEVELS}
        for row in current:
            if row.dataset_version_id == item.dataset_version_id:
                per_risk[row.risk] += 1
        if any(per_risk[risk] != item.declared(risk) for risk in CASE_RISK_LEVELS):
            raise _refuse(f"Dataset version '{item.dataset_version_id}' has case outcome rows that do not match its declared classified cases.")
    if {row.dataset_version_id for row in current} - {item.dataset_version_id for item in classification}:
        raise _refuse("A case outcome row names a dataset version without classification counts.")

    records = tuple(
        CaseOutcomeRecord(
            dataset_version_id=row.dataset_version_id,
            case_id=row.case_id,
            risk=row.risk,
            outcome=row.outcome,
            reason_codes=tuple(row.reason_codes or ()),
        )
        for row in current
    )
    keys = [(record.dataset_version_id, record.case_id) for record in records]
    if len(set(keys)) != len(keys):
        raise _refuse("A case appears in more than one candidate evaluation run.")
    cases = tuple(
        {
            "case_outcome_id": row.case_outcome_id,
            "content_hash": row.content_hash,
            "revision": row.revision,
            "evaluation_run_id": row.evaluation_run_id,
            "dataset_version_id": row.dataset_version_id,
            "case_id": row.case_id,
            "risk": row.risk,
            "outcome": row.outcome,
            "outcome_rule": row.outcome_rule,
            "reason_codes": list(row.reason_codes or ()),
            "judge": _row_proof(row),
        }
        for row in current
    )
    return VerifiedCaseOutcomes(
        records=records,
        dataset_classification=classification,
        evidence_hash=expected,
        context=dict(payload),
        cases=cases,
    )


__all__ = [
    "CONTEXT_HASH_KEY",
    "CONTEXT_KEY",
    "DETAILS_KEY",
    "EVIDENCE_VERSION",
    "JUDGE_METRIC",
    "PROOF_FIELDS",
    "CaseOutcomeAssembly",
    "CaseOutcomeDraft",
    "CaseOutcomeEvidenceError",
    "VerifiedCaseOutcomes",
    "assemble_case_outcomes",
    "persist_case_outcomes",
    "verify_case_outcome_evidence",
]
