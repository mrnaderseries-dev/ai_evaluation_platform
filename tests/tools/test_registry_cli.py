from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import EvaluatorManifest, content_hash
from ai_eval_platform.storage.models import (
    Base,
    EvaluatorManifestRecord,
    JudgeValidationExposureRecord,
    JudgeValidationLabelSetRecord,
    JudgeValidationRegistryRecord,
    JudgeValidationStudyRecord,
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
from tools.registry import cli

UTC = timezone.utc
NOW = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
TENANT = "tenant-a"
METRIC = "invented_metric"


def _sha(value: str) -> str:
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
def database(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'registry.sqlite3').as_posix()}"
    engine = create_engine(url, future=True)
    Base.metadata.create_all(engine)
    payload = EvaluatorManifest(
        metric_name=METRIC, implementation_version="invented/1", engine_kind="llm_judge", output_schema_version="out/1"
    ).canonical_payload()
    manifest_hash = content_hash(payload)
    with Session(engine) as session:
        session.add(Tenant(tenant_id=TENANT, name=TENANT, slug=TENANT))
        session.add(EvaluatorManifestRecord(manifest_hash=manifest_hash, metric_name=METRIC, implementation_version="invented/1", payload=payload))
        session.commit()
    monkeypatch.setenv("DATABASE_URL", url)
    yield engine, manifest_hash
    engine.dispose()


def _write(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _registration(manifest_hash, item_set, risk, binding_kind="PINNED_PROVIDER_REVISION"):
    return {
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


def _run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out, now=NOW)
    return code, out.getvalue()


def _register(tmp_path, manifest_hash, binding_kind="PINNED_PROVIDER_REVISION"):
    item_set, labels, risk, receipts = _fixture()
    code, output = _run("register-study", "--file", str(_write(tmp_path, "registration.json", _registration(manifest_hash, item_set, risk, binding_kind))))
    assert code == 0, output
    assert output.startswith("study ")
    return output.split()[1], labels, receipts


def _count(engine, model):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model))


def _resolve(engine, manifest_hash):
    with Session(engine) as session:
        request = JudgeValidationRequest(manifest_hash=manifest_hash, metric_name=METRIC, risk_level="LOW", tenant_id=TENANT)
        return JudgeValidationRegistry(session).resolve(request, now=datetime(2026, 12, 23, tzinfo=UTC))


def test_register_a_study_and_record_a_scored_run(tmp_path, database):
    engine, manifest_hash = database
    study_id, labels, receipts = _register(tmp_path, manifest_hash)

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts))))

    assert code == 0, output
    assert output.strip().endswith("risk=LOW status=VALIDATED")
    assert _count(engine, JudgeValidationRegistryRecord) == 1
    assert _resolve(engine, manifest_hash).reason_code is ReasonCode.VALIDATED


def test_a_mutable_alias_is_recorded_but_resolves_model_binding_unpinned(tmp_path, database):
    engine, manifest_hash = database
    study_id, labels, receipts = _register(tmp_path, manifest_hash, binding_kind="MUTABLE_ALIAS")

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts))))

    assert code == 0 and "status=INCONCLUSIVE" in output
    assert _resolve(engine, manifest_hash).reason_code is ReasonCode.MODEL_BINDING_UNPINNED


def test_an_external_label_file_never_produces_a_record(tmp_path, database):
    engine, manifest_hash = database
    study_id, labels, receipts = _register(tmp_path, manifest_hash)
    external = {
        "schema_version": "external-labels/1",
        "source_content_hash": "1" * 64,
        "item_set_content_hash": labels.item_set_content_hash,
        "claims": [{"item_id": a.item_id, "claim_id": a.claim_id, "final_label": a.final_label} for a in labels.annotations],
    }

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, external, receipts))))

    assert code == 1 and output.startswith("refused:")
    assert _count(engine, JudgeValidationRegistryRecord) == 0
    assert _count(engine, JudgeValidationLabelSetRecord) == 0
    assert _count(engine, JudgeValidationExposureRecord) == 0
    assert _resolve(engine, manifest_hash).validated is False


def test_unresolved_judge_errors_record_the_exposure_and_no_record(tmp_path, database):
    engine, manifest_hash = database
    study_id, labels, receipts = _register(tmp_path, manifest_hash)

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts, unresolved=2))))

    assert code == 1 and output.startswith("incomplete:")
    assert _count(engine, JudgeValidationExposureRecord) == 1
    assert _count(engine, JudgeValidationRegistryRecord) == 0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(extra=1),
        lambda p: p.pop("reason"),
        lambda p: p.update(schema_version="judge-validation-scored-run/0"),
        lambda p: p.update(seen_at="2026-12-02T09:00:00"),
        lambda p: p["receipts"][0].update(outcome="MAYBE"),
        lambda p: p.update(study_id="missing-study"),
        lambda p: p.update(tenant_id="tenant-missing"),
    ],
)
def test_malformed_or_foreign_scored_runs_are_refused_and_write_nothing(tmp_path, database, mutate):
    engine, manifest_hash = database
    study_id, labels, receipts = _register(tmp_path, manifest_hash)
    payload = _scored(study_id, labels.payload(), receipts)
    mutate(payload)

    code, output = _run("record", "--file", str(_write(tmp_path, "scored.json", payload)))

    assert code == 1 and output.startswith("refused:")
    assert _count(engine, JudgeValidationExposureRecord) == 0
    assert _count(engine, JudgeValidationRegistryRecord) == 0


def test_a_repeated_json_key_is_refused(tmp_path, database):
    path = tmp_path / "registration.json"
    path.write_text('{"schema_version": "judge-validation-registration/1", "schema_version": "x"}', encoding="utf-8")

    code, output = _run("register-study", "--file", str(path))

    assert code == 1 and "repeats a JSON key" in output
    assert _count(database[0], JudgeValidationStudyRecord) == 0


def test_a_missing_database_url_is_a_configuration_error_naming_the_variable(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    code, output = _run("register-study", "--file", str(tmp_path / "missing.json"))

    assert code == 2 and output.strip() == "DATABASE_URL is not set."


def test_the_cli_prints_no_item_label_or_claim_text(tmp_path, database):
    engine, manifest_hash = database
    study_id, labels, receipts = _register(tmp_path, manifest_hash)

    _, output = _run("record", "--file", str(_write(tmp_path, "scored.json", _scored(study_id, labels.payload(), receipts))))

    for forbidden in ("lamp", "Lamp", "contradicted", "supported", "item-0"):
        assert forbidden not in output
