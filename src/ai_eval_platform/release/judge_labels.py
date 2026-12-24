"""Labels for metrics produced by an unvalidated judge, recorded in decision details without affecting the decision."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.policy.engine import GATEABLE_LLM_JUDGE_METRICS
from ai_eval_platform.storage.models import EvaluatorManifestRecord
from ai_eval_platform.storage.repositories import EvaluationResultRepository

UNVALIDATED_JUDGE_DETAILS_KEY = "unvalidated_judge_metrics"
LLM_JUDGE_ENGINE_KIND = "llm_judge"
NOT_VALIDATED = "not_validated"
NO_VALIDATION_RECORD = "no_validation_record"


def _engine_kind(session: Session, manifest_hash: str | None) -> str:
    if manifest_hash is None:
        return "undeclared"
    record = session.get(EvaluatorManifestRecord, manifest_hash)
    if record is None:
        return "unknown"
    return str(dict(record.payload or {}).get("engine_kind", "unknown"))


def unvalidated_judge_metrics(session: Session, evaluation_run_ids: Iterable[str]) -> list[dict[str, Any]]:
    results = EvaluationResultRepository(session)
    kinds: dict[str, set[str]] = {}
    for evaluation_run_id in sorted(set(evaluation_run_ids)):
        for row in results.list_for_run(evaluation_run_id):
            if not row.metric_name:
                continue
            kinds.setdefault(row.metric_name, set()).add(_engine_kind(session, row.evaluator_manifest_hash))
    labels = []
    for metric_name in sorted(kinds):
        observed = kinds[metric_name]
        if LLM_JUDGE_ENGINE_KIND not in observed and metric_name not in GATEABLE_LLM_JUDGE_METRICS:
            continue
        labels.append(
            {
                "metric_name": metric_name,
                "engine_kinds": sorted(observed),
                "validation_status": NOT_VALIDATED,
                "reason_code": NO_VALIDATION_RECORD,
            }
        )
    return labels


__all__ = [
    "LLM_JUDGE_ENGINE_KIND",
    "NOT_VALIDATED",
    "NO_VALIDATION_RECORD",
    "UNVALIDATED_JUDGE_DETAILS_KEY",
    "unvalidated_judge_metrics",
]
