from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.api.models import ObservationResponse, SignalResponse
from ai_eval_platform.api.tenant_access import tenant_principal
from ai_eval_platform.storage.event_order import order_events
from ai_eval_platform.storage.models import Event, EventObservation, PersistedSignal
from ai_eval_platform.storage.postgres import get_session
from ai_eval_platform.storage.repositories import RunRepository

router = APIRouter(prefix="/runs", tags=["runs"])


def _session() -> Generator[Session, None, None]:
    session = get_session()
    try:
        yield session
    finally:
        session.close()


@router.get("/{run_id}/observations", response_model=list[ObservationResponse])
def list_run_observations(
    run_id: str,
    request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(_session),
) -> list[EventObservation]:
    principal = tenant_principal(request, session)
    run = RunRepository(session).get(
        run_id, tenant_id=principal.tenant_id, unowned=principal.unowned
    )

    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    statement = (
        select(EventObservation, Event.producer_id)
        .outerjoin(Event, Event.event_id == EventObservation.source_event_id)
        .where(EventObservation.run_id == run_id)
        .where(principal.filter_for(EventObservation.tenant_id))
    )
    return ordered_observations(session.execute(statement).all())[
        offset : offset + limit
    ]


@dataclass(frozen=True)
class _ObservedEvent:
    event_id: str
    producer_id: str | None
    sequence_number: int
    parent_event_id: str | None


def ordered_observations(rows) -> list[EventObservation]:
    by_source: dict[str, list[EventObservation]] = {}
    sources: dict[str, _ObservedEvent] = {}

    for observation, producer_id in rows:
        source = str(observation.source_event_id)
        by_source.setdefault(source, []).append(observation)
        sources.setdefault(
            source,
            _ObservedEvent(
                event_id=source,
                producer_id=producer_id,
                sequence_number=int(observation.sequence_number),
                parent_event_id=observation.parent_event_id,
            ),
        )

    ordered = order_events(sources.values()).events

    return [
        observation
        for source in ordered
        for observation in sorted(
            by_source[source.event_id], key=lambda item: str(item.observation_id)
        )
    ]


@router.get("/{run_id}/signals", response_model=list[SignalResponse])
def list_run_signals(
    run_id: str,
    request: Request,
    origin: str | None = Query(default=None, pattern="^(base_observation|detector|analysis)$"),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    session: Session = Depends(_session),
) -> list[PersistedSignal]:
    principal = tenant_principal(request, session)
    run = RunRepository(session).get(
        run_id, tenant_id=principal.tenant_id, unowned=principal.unowned
    )

    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")

    statement = (
        select(PersistedSignal)
        .where(PersistedSignal.run_id == run_id)
        .where(principal.filter_for(PersistedSignal.tenant_id))
    )
    if origin is not None:
        statement = statement.where(PersistedSignal.origin == origin)
    statement = (
        statement.order_by(PersistedSignal.detected_at, PersistedSignal.signal_id)
        .limit(limit)
        .offset(offset)
    )
    return list(session.scalars(statement))
