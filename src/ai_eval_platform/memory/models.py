from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from ai_eval_platform.storage.models import Base

# The memory index shares the platform's single declarative base so that
# ``storage.postgres.create_tables()`` creates ``persisted_memory_records``.
# A separate ``declarative_base()`` here silently excluded this table from the
# schema, so the store could never work outside tests.

_ALLOWED_KINDS = frozenset({"change", "signal", "rca_finding", "baseline"})
_ALLOWED_PRIORITIES = frozenset({"critical", "high", "medium", "low"})


def _non_empty(value: object, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")


@dataclass(frozen=True)
class MemoryTestCandidate:
    """Validated, advisory-only proposal from the Memory Gate.

    A candidate is not an executable test definition and does not authorize
    execution. Planning may record it for review, but it must not replace or
    weaken baseline requirements.
    """

    test_name: str
    capability: str
    rationale: str
    evidence_ids: tuple[str, ...]
    dataset_ids: tuple[str, ...]
    dataset_version_id: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("test_name", "capability", "rationale"):
            _non_empty(getattr(self, field_name), field_name)
        if not isinstance(self.evidence_ids, tuple) or not self.evidence_ids:
            raise ValueError("evidence_ids must be a non-empty tuple.")
        if any(not isinstance(item, str) or not item.strip() for item in self.evidence_ids):
            raise ValueError("evidence_ids must contain non-empty strings.")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("evidence_ids must not contain duplicates.")
        if not isinstance(self.dataset_ids, tuple) or not self.dataset_ids:
            raise ValueError("dataset_ids must be a non-empty tuple.")
        if any(not isinstance(item, str) or not item.strip() for item in self.dataset_ids):
            raise ValueError("dataset_ids must contain non-empty strings.")
        if len(self.dataset_ids) != len(set(self.dataset_ids)):
            raise ValueError("dataset_ids must not contain duplicates.")
        if self.dataset_version_id is not None:
            _non_empty(self.dataset_version_id, "dataset_version_id")


@dataclass(frozen=True)
class GateDecision:
    """Auditable result of Memory Gate analysis; candidates remain advisory."""

    candidates: tuple[MemoryTestCandidate, ...] = ()
    rationale: str = "Insufficient historical evidence or LLM unavailable."
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ValueError("rationale must be a non-empty string.")
        if any(not isinstance(item, str) or not item.strip() for item in self.evidence_ids):
            raise ValueError("evidence_ids must contain non-empty strings.")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("evidence_ids must not contain duplicates.")


@dataclass(frozen=True)
class MemoryEvidenceRecord:
    """Immutable evidence snapshot used by the Memory Gate."""

    evidence_id: str
    kind: str
    agent_id: str
    capability: str | None = None
    priority: str = "medium"
    rationale: str = ""
    recurrence_count: int = 1
    change_pattern_hash: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        _non_empty(self.evidence_id, "evidence_id")
        _non_empty(self.agent_id, "agent_id")
        if self.kind not in _ALLOWED_KINDS:
            raise ValueError(f"kind must be one of {sorted(_ALLOWED_KINDS)}.")
        if self.capability is not None:
            _non_empty(self.capability, "capability")
        if self.priority not in _ALLOWED_PRIORITIES:
            raise ValueError(f"priority must be one of {sorted(_ALLOWED_PRIORITIES)}.")
        if not isinstance(self.rationale, str):
            raise ValueError("rationale must be a string.")
        if isinstance(self.recurrence_count, bool) or not isinstance(self.recurrence_count, int) or self.recurrence_count < 1:
            raise ValueError("recurrence_count must be a positive integer.")
        if self.change_pattern_hash is not None:
            _non_empty(self.change_pattern_hash, "change_pattern_hash")
        if not isinstance(self.created_at, datetime):
            raise ValueError("created_at must be a datetime.")


class PersistedMemoryRecord(Base):
    """SQLAlchemy representation of the durable memory evidence index."""

    __tablename__ = "persisted_memory_records"
    __table_args__ = (
        UniqueConstraint("evidence_id", name="uq_persisted_memory_evidence_id"),
        CheckConstraint(
            "kind IN ('change', 'signal', 'rca_finding', 'baseline')",
            name="ck_persisted_memory_kind",
        ),
        CheckConstraint(
            "priority IN ('critical', 'high', 'medium', 'low')",
            name="ck_persisted_memory_priority",
        ),
        CheckConstraint("recurrence_count >= 1", name="ck_persisted_memory_recurrence"),
        Index("ix_persisted_memory_agent_kind", "agent_id", "kind"),
        Index("ix_persisted_memory_agent_created", "agent_id", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    evidence_id = Column(String(256), nullable=False)
    kind = Column(String(64), nullable=False)
    agent_id = Column(String(128), nullable=False)
    capability = Column(String(128), nullable=True)
    priority = Column(String(16), nullable=False, default="medium")
    rationale = Column(Text, nullable=False, default="")
    recurrence_count = Column(Integer, nullable=False, default=1)
    change_pattern_hash = Column(String(64), nullable=True)
    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
