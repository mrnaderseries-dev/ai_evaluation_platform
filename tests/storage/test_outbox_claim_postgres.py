"""Two PostgreSQL sessions claim disjoint outbox rows.

``SKIP LOCKED`` only exists on PostgreSQL; SQLite keeps the plain read, so this
module skips without ``DATABASE_URL`` rather than pretending a SQLite pass
proves anything about the claim.
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import OutboxEvent
from ai_eval_platform.storage.repositories import (
    OUTBOX_STATUS_CLAIMED,
    OUTBOX_STATUS_PENDING,
    OutboxEventRepository,
)

DATABASE_URL = os.environ.get("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL is not configured",
)


@pytest.fixture()
def engine():
    assert DATABASE_URL is not None
    eng = create_engine(DATABASE_URL, future=True)
    OutboxEvent.__table__.create(eng, checkfirst=True)

    try:
        yield eng
    finally:
        eng.dispose()


def _seed(engine, prefix: str, count: int) -> list[str]:
    with Session(engine) as session:
        repository = OutboxEventRepository(session)
        created = []

        for index in range(count):
            row, _ = repository.enqueue(
                event_id=f"{prefix}-event-{index}",
                aggregate_type="policy_decision",
                aggregate_id=f"{prefix}-decision-{index}",
                topic="release-decisions",
                message_key=f"{prefix}-{index}",
                payload={"index": index},
            )
            created.append(str(row.outbox_event_id))

        session.commit()

    return created


def _cleanup(engine, prefix: str) -> None:
    with Session(engine) as session:
        session.execute(
            delete(OutboxEvent).where(OutboxEvent.event_id.like(f"{prefix}-%"))
        )
        session.commit()


def test_two_sessions_claim_disjoint_rows(engine):
    prefix = f"claim-{uuid4().hex[:8]}"
    expected = _seed(engine, prefix, 4)

    try:
        first = Session(engine, expire_on_commit=False)
        second = Session(engine, expire_on_commit=False)

        try:
            claimed_first = [
                str(row.outbox_event_id)
                for row in OutboxEventRepository(first).claim_pending(
                    limit=2, owner="relay-first"
                )
            ]
            first.commit()

            claimed_second = [
                str(row.outbox_event_id)
                for row in OutboxEventRepository(second).claim_pending(
                    limit=4, owner="relay-second"
                )
            ]
            second.commit()

            assert len(claimed_first) == 2
            assert len(claimed_second) == 2
            assert set(claimed_first).isdisjoint(claimed_second)
            assert set(claimed_first) | set(claimed_second) == set(expected)

            statuses = {
                str(row.outbox_event_id): row.status
                for row in second.query(OutboxEvent).filter(
                    OutboxEvent.event_id.like(f"{prefix}-%")
                )
            }
            assert set(statuses.values()) == {OUTBOX_STATUS_CLAIMED}
            assert OUTBOX_STATUS_PENDING not in statuses.values()
        finally:
            first.close()
            second.close()
    finally:
        _cleanup(engine, prefix)


def test_released_claims_become_pending_again(engine):
    prefix = f"release-{uuid4().hex[:8]}"
    _seed(engine, prefix, 1)

    try:
        with Session(engine) as session:
            claimed = OutboxEventRepository(session).claim_pending(
                limit=1, owner="relay-release"
            )
            assert len(claimed) == 1
            session.commit()

        with Session(engine) as session:
            released = OutboxEventRepository(session).release_claims(
                owner="relay-release"
            )
            session.commit()

        assert released == 1

        with Session(engine) as session:
            row = session.query(OutboxEvent).filter(
                OutboxEvent.event_id.like(f"{prefix}-%")
            ).one()
            assert row.status == OUTBOX_STATUS_PENDING
    finally:
        _cleanup(engine, prefix)
