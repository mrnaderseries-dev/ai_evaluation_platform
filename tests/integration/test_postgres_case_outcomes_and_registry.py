from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from ai_eval_platform.cases.classification import Risk
from ai_eval_platform.cases.outcomes import CaseOutcome, CaseOutcomeResult, CaseOutcomeRule, Judgment
from ai_eval_platform.migrations import DEFAULT_MIGRATIONS_DIR, MigrationRunner, discover
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    PersistedCaseOutcome,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationRun,
    PersistedEvaluationPlan,
    PersistedEvidenceBundle,
    PersistedPlanExecution,
    Tenant,
)
from ai_eval_platform.storage.repositories import CaseOutcomeRepository
from tests.integration.postgres_support import fresh_database, requires_postgres

pytestmark = requires_postgres

COMPUTED = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
APPEND_ONLY = {
    "case_outcomes": "case_outcomes_append_only",
    "judge_validation_item_sets": "judge_validation_registry_append_only",
    "judge_validation_label_sets": "judge_validation_registry_append_only",
    "judge_validation_studies": "judge_validation_registry_append_only",
    "judge_validation_item_set_exposures": "judge_validation_registry_append_only",
    "judge_validation_records": "judge_validation_registry_append_only",
}


def _migrated(url):
    engine = create_engine(url, future=True)
    result = MigrationRunner(engine).upgrade()
    assert result.applied_versions == tuple(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
    assert MigrationRunner(engine).verify() == ()
    return engine


def _triggers(connection, table):
    rows = connection.exec_driver_sql(
        "SELECT t.tgname, p.proname FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_proc p ON p.oid = t.tgfoid "
        "WHERE c.relname = %s AND NOT t.tgisinternal",
        (table,),
    ).fetchall()
    return {tuple(row) for row in rows}


def _seed(session, tenant_id="tenant-a"):
    session.add(Tenant(tenant_id=tenant_id, name=tenant_id, slug=tenant_id))
    session.flush()
    session.add(Agent(agent_id="agent", name="agent", tenant_id=tenant_id))
    session.add(Dataset(dataset_id="ds", name="ds", tenant_id=tenant_id))
    session.flush()
    session.add(AgentVersion(agent_version_id="av", agent_id="agent", version="1", tenant_id=tenant_id))
    session.add(DatasetVersion(dataset_version_id="dv", dataset_id="ds", version="1", tenant_id=tenant_id))
    session.flush()
    session.add(EvaluationCase(case_id="case", dataset_version_id="dv", question="q", tenant_id=tenant_id))
    session.add(EvaluationRun(evaluation_run_id="run", agent_version_id="av", dataset_version_id="dv", tenant_id=tenant_id))
    session.add(
        PersistedEvaluationPlan(
            plan_id="plan", agent_id="agent", agent_type="rag", from_agent_version_id="base", to_agent_version_id="av",
            change_id="change", strategy_name="s", strategy_version="1", policy_version="4.0.0-test",
            content_hash="h" * 64, plan_payload={}, tenant_id=tenant_id,
        )
    )
    session.flush()
    session.add(PersistedPlanExecution(execution_id="exec", plan_id="plan", status="completed", tenant_id=tenant_id, evaluation_run_ids=["run"]))
    session.flush()
    session.add(
        PersistedEvidenceBundle(
            bundle_id="bundle", plan_id="plan", execution_id="exec", system_id="system", candidate_version_id="av",
            content_hash="c" * 64, tenant_id=tenant_id,
        )
    )
    session.flush()


def _outcome(session):
    return CaseOutcomeRepository(session).record(
        evidence_bundle_id="bundle", evaluation_run_id="run", case_id="case", risk=Risk.HIGH,
        result=CaseOutcomeResult(CaseOutcome.PASS, CaseOutcomeRule.ALL_PASSED, Judgment.SUPPORTED, ()),
        judge=None, judge_resolved_at=None, judge_tenant_id=None, details={}, computed_at=COMPUTED,
    )


def test_0021_and_0022_install_the_append_only_lineage_and_tenant_triggers():
    with fresh_database("ai_eval_co_trg") as url:
        engine = _migrated(url)
        try:
            with engine.connect() as connection:
                for table, function in APPEND_ONLY.items():
                    assert function in {proname for _, proname in _triggers(connection, table)}, table
                assert ("trg_case_outcomes_tenant_parent", "enforce_tenant_parent") in _triggers(connection, "case_outcomes")
                assert ("trg_judge_validation_records_lineage", "judge_validation_records_lineage") in _triggers(
                    connection, "judge_validation_records"
                )
        finally:
            engine.dispose()


@pytest.mark.parametrize("statement", ["UPDATE case_outcomes SET outcome = 'FAIL'", "DELETE FROM case_outcomes"])
def test_a_stored_case_outcome_cannot_be_updated_or_deleted(statement):
    with fresh_database("ai_eval_co_mut") as url:
        engine = _migrated(url)
        try:
            with Session(engine) as session:
                _seed(session)
                _outcome(session)
                session.commit()
                with pytest.raises(DBAPIError, match="case_outcomes is append-only"):
                    session.execute(text(statement))
                session.rollback()
        finally:
            engine.dispose()


def test_the_validated_check_refuses_an_uppercase_record_hash():
    with fresh_database("ai_eval_co_chk") as url:
        engine = _migrated(url)
        try:
            with Session(engine) as session:
                _seed(session)
                row = _outcome(session)
                session.commit()
                columns = {column.name: getattr(row, column.name) for column in PersistedCaseOutcome.__table__.columns}
                columns.update(case_outcome_id="forged", revision=2, judge_validated=True, judge_record_id="r", judge_record_content_hash="B" * 64)
                session.add(PersistedCaseOutcome(**columns))
                with pytest.raises(DBAPIError, match="ck_case_outcomes_validated_has_record"):
                    session.flush()
                session.rollback()
        finally:
            engine.dispose()


def test_a_case_outcome_cannot_claim_another_tenant():
    with fresh_database("ai_eval_co_cross") as url:
        engine = _migrated(url)
        try:
            with Session(engine) as session:
                _seed(session)
                row = _outcome(session)
                session.add(Tenant(tenant_id="tenant-b", name="tenant-b", slug="tenant-b"))
                session.commit()
                columns = {column.name: getattr(row, column.name) for column in PersistedCaseOutcome.__table__.columns}
                columns.update(case_outcome_id="forged", revision=2, tenant_id="tenant-b")
                session.add(PersistedCaseOutcome(**columns))
                with pytest.raises(DBAPIError, match="cross-tenant parent reference refused"):
                    session.flush()
                session.rollback()
        finally:
            engine.dispose()
