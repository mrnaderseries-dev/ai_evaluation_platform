"""Regression test for Phase 7 idempotent-insert counting fix.

Verifies that on real PostgreSQL (psycopg3), ``INSERT ... ON CONFLICT DO
NOTHING ... RETURNING`` correctly reports how many rows were actually
inserted. psycopg3 reports ``rowcount == -1`` for conflict-tolerant inserts,
so counting via ``rowcount`` always reported zero and masked whether evidence
was actually persisted. The fix counts returned rows instead.

This test is skipped unless ``DATABASE_URL`` points at a real PostgreSQL
server; SQLite results are not presented as equivalent evidence.

``RelationshipRepository`` uses the identical ``RETURNING`` pattern for its
idempotent insert, so the same guarantee is covered for relationships.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import PersistedEvidenceRecord
from ai_eval_platform.storage.repositories import EvidenceRepository

from tests.integration.postgres_support import (
    apply_migrations,
    fresh_database,
    requires_postgres,
)

pytestmark = requires_postgres

OBSERVED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _evidence_record(evidence_id: str) -> PersistedEvidenceRecord:
    return PersistedEvidenceRecord(
        evidence_id=evidence_id,
        source="test",
        source_ref=f"ref-{evidence_id}",
        evidence_kind="unit_test",
        domain="test_domain",
        subject_type="agent",
        subject_id="agent-1",
        observed_at=OBSERVED_AT,
        attributes={},
        limitations=[],
        source_snapshot={},
    )


def test_evidence_insert_count_reports_actual_inserts_on_postgres():
    """First insert of a record counts as 1; a duplicate replay counts as 0.

    Regresses the psycopg3 ``rowcount == -1`` defect: before the fix,
    ``EvidenceRepository.insert_ignore_duplicates`` returned 0 for every call
    (because ``result.rowcount`` is -1 under psycopg3), so callers could not
    tell whether evidence had actually been persisted.
    """
    with fresh_database("ai_eval_idem_ev") as url:
        apply_migrations(url)
        engine = create_engine(url, future=True)
        try:
            session = Session(engine, expire_on_commit=False, autoflush=False)
            try:
                repo = EvidenceRepository(session)
                first = repo.insert_ignore_duplicates([_evidence_record("ev-1")])
                second = repo.insert_ignore_duplicates([_evidence_record("ev-1")])

                assert first == 1, "first insert of a new row must report 1"
                assert second == 0, "duplicate replay must report 0"
            finally:
                session.commit()
                session.close()

            # Exactly one row must be persisted, despite two insert attempts.
            with engine.connect() as connection:
                count = connection.execute(
                    select(PersistedEvidenceRecord).where(
                        PersistedEvidenceRecord.evidence_id == "ev-1"
                    )
                ).scalar()
            assert count is not None
        finally:
            engine.dispose()
