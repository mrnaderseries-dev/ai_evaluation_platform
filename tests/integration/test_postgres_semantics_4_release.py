from __future__ import annotations

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

import ai_eval_platform.release.service as service_module
import ai_eval_platform.storage.repositories as repositories_module
from ai_eval_platform.deployment import DeploymentExecutor, RecordingDeploymentTarget, StaticHealthProbe
from ai_eval_platform.migrations import DEFAULT_MIGRATIONS_DIR, MigrationRunner, discover
from ai_eval_platform.policy.rule_catalog import PolicyOutcome, PolicyRuleId
from ai_eval_platform.release.case_outcome_evidence import CONTEXT_HASH_KEY, DETAILS_KEY, verify_case_outcome_evidence
from ai_eval_platform.storage.models import PersistedCaseOutcome, PersistedEvidenceBundle, PolicyDecision
from ai_eval_platform.storage.repositories import CaseOutcomeRepository
from tests.integration.postgres_support import SessionFactory, fresh_database, requires_postgres
from tests.release.semantics4_support import (
    N_CASES,
    NOW,
    TENANT,
    case_rows,
    count,
    decision_row,
    execute,
    plan4,
    release,
    rules4,
    seed,
    service,
)

pytestmark = requires_postgres


@pytest.fixture()
def postgres_sessions():
    with fresh_database("ai_eval_s4") as url:
        engine = create_engine(url, future=True)
        result = MigrationRunner(engine).upgrade()
        assert result.applied_versions == tuple(m.version for m in discover(DEFAULT_MIGRATIONS_DIR))
        assert result.applied_versions[-1] == "0025"
        engine.dispose()
        factory = SessionFactory(url)
        try:
            yield factory
        finally:
            factory.dispose()


def _visible(engine):
    with engine.connect() as connection:
        return (
            connection.execute(text("SELECT count(*) FROM evidence_bundles")).scalar_one(),
            connection.execute(text("SELECT count(*) FROM case_outcomes")).scalar_one(),
        )


def test_a_4_0_0_release_on_postgres_writes_rows_with_the_bundle_refuses_changes_and_re_verifies(postgres_sessions, monkeypatch):
    sessions = postgres_sessions
    seed(sessions, tenant_id=TENANT)
    release_service = service(sessions, rules4())
    observer = create_engine(sessions.url, future=True)
    original = CaseOutcomeRepository.record
    seen_mid_write = []

    def observed(self, **kwargs):
        row = original(self, **kwargs)
        if len(seen_mid_write) == 0 and self.session.query(PersistedCaseOutcome).count() == N_CASES // 2:
            seen_mid_write.append(_visible(observer))
        return row

    monkeypatch.setattr(CaseOutcomeRepository, "record", observed)
    try:
        bundle, decision = release(release_service, plan4(), "pg-v4", tenant_id=TENANT)
        committed = _visible(observer)
    finally:
        observer.dispose()
    monkeypatch.setattr(CaseOutcomeRepository, "record", original)

    assert seen_mid_write == [(0, 0)]
    assert committed == (1, N_CASES)

    assert decision.outcome is PolicyOutcome.ALLOWED
    assert decision.rule_id is PolicyRuleId.ALL_REQUIREMENTS_SATISFIED
    assert decision.decision_semantics_version == "4.0.0"
    rows = case_rows(sessions, bundle.bundle_id)
    assert len(rows) == N_CASES == count(sessions, PersistedCaseOutcome)
    assert {(row.tenant_id, row.outcome, row.revision) for row in rows} == {(TENANT, "PASS", 1)}
    assert {row.computed_at for row in rows} == {NOW}

    victim = rows[0].case_outcome_id
    for statement in (
        "UPDATE case_outcomes SET outcome = 'FAIL' WHERE case_outcome_id = :id",
        "DELETE FROM case_outcomes WHERE case_outcome_id = :id",
    ):
        with pytest.raises(DBAPIError, match="case_outcomes is append-only"):
            with sessions.engine.begin() as connection:
                connection.execute(text(statement), {"id": victim})
    assert [(row.case_outcome_id, row.content_hash, row.outcome) for row in case_rows(sessions, bundle.bundle_id)] == [
        (row.case_outcome_id, row.content_hash, row.outcome) for row in rows
    ]

    recorded = decision_row(sessions, decision.decision_id)
    snapshot = release_service.snapshot_from_bundle(bundle.bundle_id)
    with sessions() as session:
        verified = verify_case_outcome_evidence(
            session, snapshot=snapshot, evidence_bundle_id=bundle.bundle_id, bundle_tenant_id=TENANT
        )
    assert verified.evidence_hash == snapshot.context[CONTEXT_HASH_KEY] == recorded.details[DETAILS_KEY]["evidence_hash"]
    assert len(verified.records) == N_CASES

    again = release_service.decide(bundle.bundle_id)
    assert (again.decision_id, again.outcome) == (decision.decision_id, decision.outcome)
    assert count(sessions, PolicyDecision) == 1

    executor = DeploymentExecutor(session_factory=sessions, target=RecordingDeploymentTarget(), health_probe=StaticHealthProbe())
    assert executor.authorize(decision_id=decision.decision_id, environment_name="production").authorization_id


def test_a_failed_row_write_on_postgres_leaves_no_bundle_and_no_rows(postgres_sessions, monkeypatch):
    sessions = postgres_sessions
    seed(sessions)
    release_service = service(sessions, rules4())
    execution_id = execute(release_service, plan4(), "pg-v4-atomic")
    original = CaseOutcomeRepository.record
    calls = []

    def failing(self, **kwargs):
        calls.append(kwargs["case_id"])
        if len(calls) == 50:
            raise repositories_module.CaseOutcomeIntegrityError("injected failure")
        return original(self, **kwargs)

    monkeypatch.setattr(CaseOutcomeRepository, "record", failing)
    with pytest.raises(service_module.SnapshotValidationError):
        release_service.snapshot_evidence(execution_id)

    assert len(calls) == 50
    assert count(sessions, PersistedCaseOutcome) == 0
    assert count(sessions, PersistedEvidenceBundle) == 0
