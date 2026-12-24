from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import EvaluatorManifest, content_hash
from ai_eval_platform.migrations import MigrationRunner
from ai_eval_platform.storage.models import (
    EvaluatorManifestRecord,
    JudgeValidationExposureRecord,
    JudgeValidationLabelSetRecord,
    JudgeValidationRegistryRecord,
    Tenant,
)
from ai_eval_platform.storage.validation_registry import JudgeValidationRegistry
from ai_eval_platform.validation.derivation import JudgeValidationRequest, ReasonCode
from ai_eval_platform.validation.item_set import (
    AnswerOrigin,
    ItemClaim,
    SourceDocument,
    ValidationItem,
    build_item_set,
    build_risk_assignment,
)
from ai_eval_platform.validation.labels import ClaimAnnotation, ResolutionMethod, build_label_set
from tests.integration.postgres_support import fresh_database, requires_postgres
from tools.registry import cli

pytestmark = requires_postgres

UTC = timezone.utc
NOW = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
TENANT = "tenant-a"
METRIC = "invented_metric"


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fixture(bad=22, good=22):
    items, annotations, receipts = [], [], []
    for index in range(1, bad + good + 1):
        is_bad = index <= bad
        body = f"Invented document {index}. The lamp is blue."
        item_id = f"item-{index:03d}"
        items.append(
            ValidationItem(
                item_id=item_id,
                question=f"What colour is lamp {index}?",
                source_document=SourceDocument(document_id=f"doc-{index}", content_hash=_sha(body), text=body),
                answer=f"Lamp {index} is blue.",
                answer_origin=AnswerOrigin.REAL_AGENT_OUTPUT,
                claims=(ItemClaim(claim_id="c1", text=f"Lamp {index} is blue."),),
            )
        )
        label = "contradicted" if is_bad else "supported"
        annotations.append(
            ClaimAnnotation(
                item_id=item_id, claim_id="c1", annotator_labels={"ann-a": label, "ann-b": label}, final_label=label,
                resolution_method=ResolutionMethod.NOT_NEEDED, resolution_ref=None,
            )
        )
        receipts.append({"item_id": item_id, "outcome": "REJECT" if is_bad else "ACCEPT", "ambiguous_verdict_count": 0})
    item_set = build_item_set(items)
    labels = build_label_set(item_set, annotations, annotators=("ann-a", "ann-b"), label_origin="human", annotation_isolation_attested=True)
    risk = build_risk_assignment(item_set, {entry.item_id: "LOW" for entry in item_set.items})
    return item_set, labels, risk, receipts


@pytest.fixture()
def migrated(monkeypatch):
    with fresh_database("ai_eval_reg_cli") as url:
        engine = create_engine(url, future=True)
        MigrationRunner(engine).upgrade()
        payload = EvaluatorManifest(
            metric_name=METRIC, implementation_version="invented/1", engine_kind="llm_judge", output_schema_version="out/1"
        ).canonical_payload()
        manifest_hash = content_hash(payload)
        with Session(engine) as session:
            session.add(Tenant(tenant_id=TENANT, name=TENANT, slug=TENANT))
            session.add(EvaluatorManifestRecord(manifest_hash=manifest_hash, metric_name=METRIC, implementation_version="invented/1", payload=payload))
            session.commit()
        monkeypatch.setenv("DATABASE_URL", url)
        try:
            yield engine, manifest_hash
        finally:
            engine.dispose()


def _write(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _run(*argv):
    out = io.StringIO()
    return cli.main(list(argv), out=out, now=NOW), out.getvalue()


def _register(tmp_path, manifest_hash, binding_kind="PINNED_PROVIDER_REVISION"):
    item_set, labels, risk, receipts = _fixture()
    registration = {
        "schema_version": "judge-validation-registration/1",
        "tenant_id": TENANT,
        "study_kind": "CONFIRMATORY",
        "manifest_hash": manifest_hash,
        "metric_name": METRIC,
        "items": item_set.payload(),
        "risk_assignment": risk.payload(),
        "model_binding_kind": binding_kind,
        "model_binding_reference": "provider-model@2026-11-30",
        "tuning_content_hashes": ["0" * 64],
        "provenance_attestation": "The tuning list is complete to the operator's knowledge.",
        "registered_by": "operator-1",
        "registered_at": "2026-12-01T09:00:00+00:00",
    }
    code, output = _run("register-study", "--file", str(_write(tmp_path, "registration.json", registration)))
    assert code == 0, output
    return output.split()[1], labels, receipts


def _scored(study_id, labels_payload, receipts, unresolved=0):
    return {
        "schema_version": "judge-validation-scored-run/1",
        "tenant_id": TENANT,
        "study_id": study_id,
        "record_type": "VALIDATION",
        "labels": labels_payload,
        "receipts": receipts,
        "judge_outputs_content_hash": "e" * 64,
        "unresolved_error_count": unresolved,
        "resolved_judge_error_count": 0,
        "seen_at": "2026-12-02T09:00:00+00:00",
        "valid_from": "2026-12-03T00:00:00+00:00",
        "valid_until": (datetime(2026, 12, 3, tzinfo=UTC) + timedelta(days=90)).isoformat(),
        "recorded_by": "operator-1",
        "reason": None,
    }


def _count(engine, model):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model))


def _resolve(engine, manifest_hash):
    with Session(engine) as session:
        request = JudgeValidationRequest(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id=TENANT)
        return JudgeValidationRegistry(session).resolve(request, now=datetime(2026, 12, 23, tzinfo=UTC))


def test_the_cli_registers_and_records_a_validated_study_on_postgresql(tmp_path, migrated):
    engine, manifest_hash = migrated
    study_id, labels, receipts = _register(tmp_path, manifest_hash)

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts))))

    assert code == 0, output
    assert output.strip().endswith("risk=LOW status=VALIDATED")
    assert _resolve(engine, manifest_hash).reason_code is ReasonCode.VALIDATED


def test_a_mutable_alias_resolves_model_binding_unpinned_on_postgresql(tmp_path, migrated):
    engine, manifest_hash = migrated
    study_id, labels, receipts = _register(tmp_path, manifest_hash, binding_kind="MUTABLE_ALIAS")

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts))))

    assert code == 0 and "status=INCONCLUSIVE" in output
    assert _resolve(engine, manifest_hash).reason_code is ReasonCode.MODEL_BINDING_UNPINNED


def test_a_refused_run_writes_nothing_on_postgresql(tmp_path, migrated):
    engine, manifest_hash = migrated
    study_id, labels, receipts = _register(tmp_path, manifest_hash)
    external = {
        "schema_version": "external-labels/1",
        "source_content_hash": "1" * 64,
        "item_set_content_hash": labels.item_set_content_hash,
        "claims": [{"item_id": a.item_id, "claim_id": a.claim_id, "final_label": a.final_label} for a in labels.annotations],
    }

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, external, receipts))))

    assert code == 1 and output.startswith("refused:")
    assert _count(engine, JudgeValidationExposureRecord) == 0
    assert _count(engine, JudgeValidationLabelSetRecord) == 0
    assert _count(engine, JudgeValidationRegistryRecord) == 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE judge_validation_records SET recorded_by = 'someone-else'",
        "DELETE FROM judge_validation_records",
        "UPDATE judge_validation_label_sets SET annotator_count = 3",
        "DELETE FROM judge_validation_studies",
    ],
)
def test_registry_rows_written_by_the_cli_cannot_be_changed_on_postgresql(tmp_path, migrated, statement):
    engine, manifest_hash = migrated
    study_id, labels, receipts = _register(tmp_path, manifest_hash)
    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts))))
    assert code == 0, output

    with pytest.raises(DBAPIError, match="is append-only"):
        with engine.begin() as connection:
            connection.execute(text(statement))
    assert _resolve(engine, manifest_hash).reason_code is ReasonCode.VALIDATED
