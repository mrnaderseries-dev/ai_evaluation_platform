from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .models import MemoryEvidenceRecord, PersistedMemoryRecord


class MemoryEvidenceStore:
    """Append-only, idempotent persistence adapter for Memory Gate evidence.

    Duplicate evidence IDs are ignored rather than silently overwriting an
    existing historical record. Transaction ownership remains with the caller;
    this repository only adds/flushes and never commits.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def fetch_for_agent(
        self,
        agent_id: str,
        *,
        kinds: tuple[str, ...] | None = None,
        limit: int = 100,
    ) -> tuple[MemoryEvidenceRecord, ...]:
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ValueError("agent_id must be a non-empty string.")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        if kinds is not None and any(not isinstance(kind, str) or not kind.strip() for kind in kinds):
            raise ValueError("kinds must contain non-empty strings.")

        query = self._session.query(PersistedMemoryRecord).filter(
            PersistedMemoryRecord.agent_id == agent_id
        )
        if kinds:
            query = query.filter(PersistedMemoryRecord.kind.in_(kinds))
        records = (
            query.order_by(
                PersistedMemoryRecord.recurrence_count.desc(),
                PersistedMemoryRecord.created_at.asc(),
                PersistedMemoryRecord.evidence_id.asc(),
            )
            .limit(limit)
            .all()
        )
        return tuple(
            MemoryEvidenceRecord(
                evidence_id=record.evidence_id,
                kind=record.kind,
                agent_id=record.agent_id,
                capability=record.capability,
                priority=record.priority,
                rationale=record.rationale,
                recurrence_count=record.recurrence_count,
                change_pattern_hash=record.change_pattern_hash,
                created_at=record.created_at or datetime.now(timezone.utc),
            )
            for record in records
        )

    def upsert(self, record: MemoryEvidenceRecord) -> None:
        """Insert once by evidence ID; duplicate IDs do not mutate history."""
        if not isinstance(record, MemoryEvidenceRecord):
            raise TypeError("record must be a MemoryEvidenceRecord.")

        values = {
            "evidence_id": record.evidence_id,
            "kind": record.kind,
            "agent_id": record.agent_id,
            "capability": record.capability,
            "priority": record.priority,
            "rationale": record.rationale,
            "recurrence_count": record.recurrence_count,
            "change_pattern_hash": record.change_pattern_hash,
            "created_at": record.created_at,
        }
        dialect = self._session.get_bind().dialect.name
        if dialect == "postgresql":
            statement = pg_insert(PersistedMemoryRecord).values(**values).on_conflict_do_nothing(
                index_elements=[PersistedMemoryRecord.evidence_id]
            )
        elif dialect == "sqlite":
            statement = sqlite_insert(PersistedMemoryRecord).values(**values).on_conflict_do_nothing(
                index_elements=[PersistedMemoryRecord.evidence_id]
            )
        else:
            raise NotImplementedError(
                f"MemoryEvidenceStore idempotent insert is unsupported for dialect {dialect!r}."
            )
        result = self._session.execute(statement)
        self._session.flush()
        if result.rowcount == 0:
            # Insert-first conflict handling avoids a check-then-insert race.
            # A duplicate identity is only idempotent when its immutable
            # payload agrees with the already-persisted evidence.
            existing = (
                self._session.query(PersistedMemoryRecord)
                .filter_by(evidence_id=record.evidence_id)
                .one_or_none()
            )
            if existing is None:
                raise RuntimeError(
                    "Evidence insert conflicted but the existing row could not be read."
                )
            existing_payload = (
                existing.kind,
                existing.agent_id,
                existing.capability,
                existing.priority,
                existing.rationale,
                existing.recurrence_count,
                existing.change_pattern_hash,
            )
            incoming_payload = (
                record.kind,
                record.agent_id,
                record.capability,
                record.priority,
                record.rationale,
                record.recurrence_count,
                record.change_pattern_hash,
            )
            if existing_payload != incoming_payload:
                raise ValueError(
                    f"Conflicting payload for existing evidence_id {record.evidence_id!r}."
                )

    def batch_upsert(self, records: Iterable[MemoryEvidenceRecord]) -> None:
        for record in records:
            self.upsert(record)
