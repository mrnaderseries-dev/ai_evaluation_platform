from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from .coverage_gaps import CoverageGapRepository, GapKind, GapTotal
from .models import (
    AgentVersion,
    CoverageGapOccurrence,
    CoverageGapResolution,
    new_id,
    utc_now,
)
from .repositories import EntityNotFoundError, _tenant_scope

MAX_REASON_LENGTH = 500
MAX_NAME_LENGTH = 255


class Resolution(str, Enum):
    FIX_AGENT = "FIX_AGENT"
    FIX_ADAPTER = "FIX_ADAPTER"
    EXTEND_CONTRACT = "EXTEND_CONTRACT"
    CORRECT_REFUSAL = "CORRECT_REFUSAL"
    NOT_NOW = "NOT_NOW"


FIXES = frozenset({Resolution.FIX_AGENT, Resolution.FIX_ADAPTER})


class GapStatus(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    REGRESSED = "REGRESSED"


@dataclass(frozen=True)
class GapState:
    agent_version_id: str | None
    kind: str
    code: str
    count: int
    first_seen: datetime
    last_seen: datetime
    status: GapStatus
    resolution: Resolution | None = None
    reason: str | None = None
    resolved_by: str | None = None
    resolved_at: datetime | None = None


@dataclass(frozen=True)
class FrequentGaps:
    rows: tuple[tuple[GapTotal, GapStatus], ...]
    cut: bool


def _worst(statuses: set[GapStatus]) -> GapStatus:
    for status in (GapStatus.REGRESSED, GapStatus.OPEN):
        if status in statuses:
            return status
    return GapStatus.CLOSED if statuses else GapStatus.OPEN


def _short_text(value: str, label: str, limit: int) -> str:
    text = value.strip()

    if not text or len(text) > limit:
        raise ValueError(f"{label} needs 1 to {limit} characters")
    return text


def _status(
    resolution: Resolution | None, resolved_at: datetime | None, last_seen: datetime
) -> GapStatus:
    if resolution is None or resolved_at is None:
        return GapStatus.OPEN
    if resolution in FIXES and last_seen > resolved_at:
        return GapStatus.REGRESSED
    return GapStatus.CLOSED


class GapResolutionRepository:
    def __init__(
        self, session: Session, *, clock: Callable[[], datetime] = utc_now
    ) -> None:
        self.session = session
        self._clock = clock

    def resolve(
        self,
        agent_version_id: str,
        kind: GapKind,
        code: str,
        resolution: Resolution,
        *,
        reason: str,
        resolved_by: str,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> CoverageGapResolution:
        row = CoverageGapResolution(
            resolution_id=new_id(),
            agent_version_id=agent_version_id,
            kind=GapKind(kind).value,
            code=code,
            resolution=Resolution(resolution).value,
            reason=_short_text(reason, "reason", MAX_REASON_LENGTH),
            resolved_by=_short_text(resolved_by, "resolved_by", MAX_NAME_LENGTH),
        )
        version = self.session.scalar(
            _tenant_scope(
                select(AgentVersion).where(
                    AgentVersion.agent_version_id == agent_version_id
                ),
                AgentVersion,
                tenant_id,
                unowned,
            )
        )
        seen = version is not None and self.session.scalar(
            select(CoverageGapOccurrence.gap_id)
            .where(
                CoverageGapOccurrence.agent_version_id == agent_version_id,
                CoverageGapOccurrence.kind == row.kind,
                CoverageGapOccurrence.code == code,
            )
            .limit(1)
        )

        if not seen:
            raise EntityNotFoundError(
                "No coverage gap of this kind and code is recorded for the "
                "agent version."
            )

        row.tenant_id = version.tenant_id
        row.resolved_at = self._clock()
        self.session.add(row)
        self.session.flush()
        return row

    def states(
        self,
        *,
        agent_version_id: str | None = None,
        tenant_id: str | None = None,
        unowned: bool = False,
        limit: int | None = 100,
    ) -> list[GapState]:
        gap = CoverageGapOccurrence
        seen = _tenant_scope(
            select(
                gap.agent_version_id,
                gap.kind,
                gap.code,
                func.count().label("occurrences"),
                func.min(gap.occurred_at).label("first_seen"),
                func.max(gap.occurred_at).label("last_seen"),
            ),
            gap,
            tenant_id,
            unowned,
        ).group_by(gap.agent_version_id, gap.kind, gap.code)

        if agent_version_id is not None:
            seen = seen.where(gap.agent_version_id == agent_version_id)

        gaps = seen.subquery()
        made = CoverageGapResolution
        latest = select(
            made,
            func.row_number()
            .over(
                partition_by=(made.agent_version_id, made.kind, made.code),
                order_by=(made.resolved_at.desc(), made.resolution_id.desc()),
            )
            .label("position"),
        ).subquery()
        statement = (
            select(
                gaps,
                latest.c.resolution,
                latest.c.reason,
                latest.c.resolved_by,
                latest.c.resolved_at,
            )
            .outerjoin(
                latest,
                and_(
                    latest.c.agent_version_id == gaps.c.agent_version_id,
                    latest.c.kind == gaps.c.kind,
                    latest.c.code == gaps.c.code,
                    latest.c.position == 1,
                ),
            )
            .order_by(
                gaps.c.occurrences.desc(),
                gaps.c.kind,
                gaps.c.code,
                gaps.c.agent_version_id,
            )
            .limit(limit)
        )
        states: list[GapState] = []

        for row in self.session.execute(statement):
            resolution = None if row.resolution is None else Resolution(row.resolution)
            states.append(
                GapState(
                    agent_version_id=row.agent_version_id,
                    kind=row.kind,
                    code=row.code,
                    count=row.occurrences,
                    first_seen=row.first_seen,
                    last_seen=row.last_seen,
                    status=_status(resolution, row.resolved_at, row.last_seen),
                    resolution=resolution,
                    reason=row.reason,
                    resolved_by=row.resolved_by,
                    resolved_at=row.resolved_at,
                )
            )
        return states

    def frequent(self, tenant_id: str, *, limit: int) -> FrequentGaps:
        """
        One tenant's gaps by kind and code, most frequent first.

        A resolution belongs to one agent version. A line that covers several
        versions shows the worst of their states: REGRESSED, OPEN, CLOSED.
        """
        totals = CoverageGapRepository(self.session).totals(
            tenant_id=tenant_id, limit=limit + 1
        )
        statuses: dict[tuple[str, str], set[GapStatus]] = {}

        for state in self.states(tenant_id=tenant_id, limit=None):
            statuses.setdefault((state.kind, state.code), set()).add(state.status)

        return FrequentGaps(
            rows=tuple(
                (total, _worst(statuses.get((total.kind, total.code), set())))
                for total in totals[:limit]
            ),
            cut=len(totals) > limit,
        )


__all__ = [
    "FrequentGaps",
    "GapResolutionRepository",
    "GapState",
    "GapStatus",
    "Resolution",
]
