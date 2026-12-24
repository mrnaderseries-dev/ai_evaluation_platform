"""Claim ownership for outbox rows, on PostgreSQL.

A relay may release or acknowledge only rows it claimed. The pre-fix
repository has no owner column and ``release_claims()`` returns every
``claimed`` row to ``pending``, including a row another live relay is
publishing. These tests fail against that behaviour; they exist to prove the
defect before it is fixed and to keep the ownership rule afterwards.
"""

from __future__ import annotations

import os
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import OutboxEvent, utc_now
from ai_eval_platform.storage.repositories import OutboxEventRepository

DATABASE_URL = os.environ.get("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL is not configured",
)

RELAY_A = "relay-a"
RELAY_B = "relay-b"


@pytest.fixture()
def engine():
    assert DATABASE_URL is not None
    eng = create_engine(DATABASE_URL, future=True)
    OutboxEvent.__table__.create(eng, checkfirst=True)

    try:
        yield eng
    finally:
        eng.dispose()


def _seed(engine, prefix: str, count: int = 1) -> list[str]:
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


def _status(engine, outbox_event_id: str) -> str:
    with Session(engine) as session:
        return str(session.get(OutboxEvent, outbox_event_id).status)


def test_relay_b_cannot_release_relay_as_active_claim(engine):
    prefix = f"ownership-{uuid4().hex[:8]}"
    (outbox_event_id,) = _seed(engine, prefix)

    try:
        with Session(engine) as session:
            claimed = OutboxEventRepository(session).claim_pending(
                limit=1, owner=RELAY_A
            )
            assert [str(row.outbox_event_id) for row in claimed] == [
                outbox_event_id
            ]
            session.commit()

        with Session(engine) as session:
            released = OutboxEventRepository(session).release_claims(
                owner=RELAY_B
            )
            session.commit()

        assert released == 0
        assert _status(engine, outbox_event_id) == "claimed"
    finally:
        _cleanup(engine, prefix)


def test_relay_a_can_release_its_own_claim(engine):
    prefix = f"own-release-{uuid4().hex[:8]}"
    (outbox_event_id,) = _seed(engine, prefix)

    try:
        with Session(engine) as session:
            OutboxEventRepository(session).claim_pending(limit=1, owner=RELAY_A)
            session.commit()

        with Session(engine) as session:
            released = OutboxEventRepository(session).release_claims(
                owner=RELAY_A
            )
            session.commit()

        assert released == 1
        assert _status(engine, outbox_event_id) == "pending"
    finally:
        _cleanup(engine, prefix)


def test_relay_b_can_reclaim_an_expired_claim(engine):
    prefix = f"expired-{uuid4().hex[:8]}"
    (outbox_event_id,) = _seed(engine, prefix)

    try:
        past = utc_now() - timedelta(seconds=30)

        with Session(engine) as session:
            OutboxEventRepository(session).claim_pending(
                limit=1, owner=RELAY_A, lease_seconds=5, now=past
            )
            session.commit()

        with Session(engine) as session:
            released = OutboxEventRepository(session).release_claims(
                owner=RELAY_B
            )
            session.commit()

        assert released == 1
        assert _status(engine, outbox_event_id) == "pending"
    finally:
        _cleanup(engine, prefix)


def test_a_stale_relay_cannot_acknowledge_after_another_reclaimed(engine):
    prefix = f"stale-ack-{uuid4().hex[:8]}"
    (outbox_event_id,) = _seed(engine, prefix)

    try:
        past = utc_now() - timedelta(seconds=30)

        with Session(engine) as session:
            OutboxEventRepository(session).claim_pending(
                limit=1, owner=RELAY_A, lease_seconds=5, now=past
            )
            session.commit()

        with Session(engine) as session:
            OutboxEventRepository(session).release_claims(owner=RELAY_B)
            claimed = OutboxEventRepository(session).claim_pending(
                limit=1, owner=RELAY_B
            )
            assert len(claimed) == 1
            session.commit()

        with Session(engine) as session:
            acknowledged = OutboxEventRepository(session).acknowledge(
                outbox_event_id, owner=RELAY_A
            )
            session.commit()

        assert acknowledged is False
        assert _status(engine, outbox_event_id) == "claimed"
    finally:
        _cleanup(engine, prefix)


def test_acknowledgement_by_the_owner_publishes_the_row(engine):
    prefix = f"owner-ack-{uuid4().hex[:8]}"
    (outbox_event_id,) = _seed(engine, prefix)

    try:
        with Session(engine) as session:
            OutboxEventRepository(session).claim_pending(limit=1, owner=RELAY_A)
            session.commit()

        with Session(engine) as session:
            acknowledged = OutboxEventRepository(session).acknowledge(
                outbox_event_id, owner=RELAY_A
            )
            session.commit()

        assert acknowledged is True
        assert _status(engine, outbox_event_id) == "published"
    finally:
        _cleanup(engine, prefix)
