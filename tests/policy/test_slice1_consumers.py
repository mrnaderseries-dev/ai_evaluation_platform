from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine

from ai_eval_platform.api.release_routes import _status as execution_status
from ai_eval_platform.ingestion.outbox import OUTBOX_SCHEMA_VERSION, release_decision_event
from ai_eval_platform.migrations import check_expectations, discover, load_manifest, read_migration
from ai_eval_platform.migrations.runner import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.observability.metrics import _bounded_decision_label
from ai_eval_platform.policy.rule_catalog import DECISION_SEMANTICS_VERSION
from ai_eval_platform.storage.models import Base, PolicyDecision


class _Execution:
    status = "completed"
    evaluation_run_ids = ()


def test_api_status_maps_review_and_inconclusive():
    review_decision = PolicyDecision(outcome="review")
    inconclusive_decision = PolicyDecision(outcome="inconclusive")
    assert execution_status(_Execution(), review_decision) == "review"
    assert execution_status(_Execution(), inconclusive_decision) == "inconclusive"
    assert execution_status(_Execution(), PolicyDecision(outcome="allowed", decision_semantics_version="2.0.0")) == "allowed"
    assert execution_status(_Execution(), PolicyDecision(outcome="allowed", decision_semantics_version="1.0.0")) == "failed"
    assert execution_status(_Execution(), PolicyDecision(outcome="allowed", decision_semantics_version="9.9.9")) == "failed"
    assert execution_status(_Execution(), PolicyDecision(outcome="allowed", decision_semantics_version=None)) == "failed"
    assert execution_status(_Execution(), PolicyDecision(outcome="unknown")) == "failed"
    assert execution_status(_Execution(), PolicyDecision(outcome="blocked")) == "blocked"


def test_outbox_schema_1_1_with_semantics_fields():
    event_id, payload = release_decision_event(
        decision_id="dec-1",
        execution_id="exec-1",
        plan_id="plan-1",
        evidence_bundle_id="bundle-1",
        outcome="inconclusive",
        rule_id="evaluation_sample_below_floor",
        reasons=("sample",),
        missing_requirements=("evidence.evaluated_cases",),
        policy_name="release",
        policy_version="1.7.0",
        policy_content_hash="hash-1",
        candidate_version_id="v2",
        baseline_version_id=None,
        evidence_ids=("ev-1",),
        decided_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
        decision_semantics_version="2.0.0",
        rule_category="measurement_sufficiency",
    )
    assert OUTBOX_SCHEMA_VERSION == "1.1"
    assert payload["schema_version"] == "1.1"
    assert payload["decision_semantics_version"] == "2.0.0"
    assert payload["rule_category"] == "measurement_sufficiency"
    assert payload["outcome"] == "inconclusive"


def test_metrics_decision_label_is_bounded():
    assert _bounded_decision_label("inconclusive") == "inconclusive"
    assert _bounded_decision_label("review") == "review"
    assert _bounded_decision_label("something-unbounded-and-attacker-controlled") == "unknown"


def test_migration_0019_packaged_manifest_orm():
    migrations = discover(DEFAULT_MIGRATIONS_DIR)
    (migration,) = [m for m in migrations if m.version == "0019"]
    assert migration.filename == "0019_decision_semantics_version.sql"
    manifest = load_manifest(DEFAULT_MIGRATIONS_DIR / "expectations.json")
    assert manifest["0019"].checksum == read_migration(migration.path).checksum
    described = {item.describe() for item in manifest["0019"].objects}
    assert described == {"column policy_decisions.decision_semantics_version"}
    sql = Path(migration.path).read_text(encoding="utf-8")
    assert "decision_semantics_version VARCHAR(32) NOT NULL DEFAULT '1.0.0'" in sql
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    try:
        with engine.connect() as connection:
            assert check_expectations(connection, manifest["0019"]) == ()
    finally:
        engine.dispose()
    column = PolicyDecision.__table__.c.decision_semantics_version
    assert column.default.arg == "1.0.0"
    assert "1.0.0" in str(column.server_default.arg)
    assert DECISION_SEMANTICS_VERSION == "2.0.0"
