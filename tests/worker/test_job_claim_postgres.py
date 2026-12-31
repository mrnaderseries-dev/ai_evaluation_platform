"""Concurrent job claiming and lease recovery, on real PostgreSQL.

SQLite has no ``FOR UPDATE SKIP LOCKED``; only these tests prove that two
workers receive disjoint jobs, that a live claim is not stolen, and that an
expired claim is recoverable.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import (
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    Tenant,
)
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_PENDING,
    JOB_STATUS_RUNNING,
    PersistedPlanExecutionRepository,
)

DATABASE_URL = os.environ.get("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL is not configured",
)

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def engine():
    assert DATABASE_URL is not None
    eng = create_engine(DATABASE_URL, future=True)
    Tenant.__table__.create(eng, checkfirst=True)
    PersistedEvaluationPlan.__table__.create(eng, checkfirst=True)
    PersistedPlanExecution.__table__.create(eng, checkfirst=True)

    try:
        yield eng
    finally:
        eng.dispose()


def _seed(engine, prefix: str, count: int = 2) -> list[PersistedPlanExecution]:
    with Session(engine) as session:
        for index in range(count):
            session.add(
                PersistedEvaluationPlan(
                    plan_id=f"{prefix}-plan-{index}",
                    agent_id="agent-1",
                    agent_type="agentic_rag",
                    from_agent_version_id="v1",
                    to_agent_version_id="v2",
                    change_id=f"{prefix}-change-{index}",
                    strategy_name="agentic_rag",
                    strategy_version="1",
                    policy_version="policy-1",
                    content_hash="hash",
                    plan_payload={},
                )
            )
        session.flush()

        for index in range(count):
            session.add(
                PersistedPlanExecution(
                    execution_id=f"{prefix}-exec-{index}",
                    plan_id=f"{prefix}-plan-{index}",
                    status=JOB_STATUS_PENDING,
                )
            )

        session.commit()

    return []


def _cleanup(engine, prefix: str) -> None:
    with Session(engine) as session:
        session.execute(
            delete(PersistedPlanExecution).where(
                PersistedPlanExecution.plan_id.like(f"{prefix}-%")
            )
        )
        session.execute(
            delete(PersistedEvaluationPlan).where(
                PersistedEvaluationPlan.plan_id.like(f"{prefix}-%")
            )
        )
        session.commit()


def test_two_workers_claim_disjoint_jobs(engine):
    prefix = f"jobs-{uuid4().hex[:8]}"
    _seed(engine, prefix, 2)

    try:
        first = Session(engine, expire_on_commit=False)
        second = Session(engine, expire_on_commit=False)

        try:
            claimed_first = PersistedPlanExecutionRepository(first).claim_jobs(
                owner="worker-a", lease_seconds=60, limit=1, now=BASE
            )
            first.commit()

            claimed_second = PersistedPlanExecutionRepository(second).claim_jobs(
                owner="worker-b", lease_seconds=60, limit=1, now=BASE
            )
            second.commit()

            assert len(claimed_first) == 1
            assert len(claimed_second) == 1
            assert set(claimed_first).isdisjoint(claimed_second)
        finally:
            first.close()
            second.close()
    finally:
        _cleanup(engine, prefix)


def test_a_live_claim_is_not_claimed_by_another_worker(engine):
    prefix = f"live-{uuid4().hex[:8]}"
    _seed(engine, prefix, 1)

    try:
        with Session(engine) as session:
            assert PersistedPlanExecutionRepository(session).claim_jobs(
                owner="worker-a", lease_seconds=60, limit=1, now=BASE
            )
            session.commit()

        with Session(engine) as session:
            stolen = PersistedPlanExecutionRepository(session).claim_jobs(
                owner="worker-b", lease_seconds=60, limit=1, now=BASE
            )
            session.commit()

        assert stolen == []
    finally:
        _cleanup(engine, prefix)


def test_an_expired_queued_claim_is_recoverable(engine):
    prefix = f"expired-{uuid4().hex[:8]}"
    _seed(engine, prefix, 1)

    try:
        with Session(engine) as session:
            assert PersistedPlanExecutionRepository(session).claim_jobs(
                owner="worker-a",
                lease_seconds=5,
                limit=1,
                now=BASE,
            )
            session.commit()

        later = BASE + timedelta(seconds=30)

        with Session(engine) as session:
            recovered = PersistedPlanExecutionRepository(session).claim_jobs(
                owner="worker-b", lease_seconds=60, limit=1, now=later
            )
            session.commit()

        assert recovered == [f"{prefix}-exec-0"]
    finally:
        _cleanup(engine, prefix)


def test_a_running_job_with_an_expired_lease_is_recoverable(engine):
    prefix = f"abandoned-{uuid4().hex[:8]}"
    _seed(engine, prefix, 1)

    try:
        with Session(engine) as session:
            row = session.get(PersistedPlanExecution, f"{prefix}-exec-0")
            row.status = JOB_STATUS_RUNNING
            row.lease_owner = "dead-worker"
            row.lease_expires_at = BASE - timedelta(minutes=1)
            session.commit()

        with Session(engine) as session:
            recovered = PersistedPlanExecutionRepository(session).claim_jobs(
                owner="worker-b", lease_seconds=60, limit=1, now=BASE,
                recover_lost=lambda _execution_id, token: token + 1,
            )
            session.commit()

        assert recovered == [f"{prefix}-exec-0"]
    finally:
        _cleanup(engine, prefix)


def test_a_claim_returns_each_jobs_traceparent_and_resets_on_the_next_claim(engine):
    prefix = f"trace-{uuid4().hex[:8]}"
    _seed(engine, prefix, 2)
    traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"

    try:
        with Session(engine) as session:
            session.get(PersistedPlanExecution, f"{prefix}-exec-0").traceparent = traceparent
            session.commit()

        with Session(engine) as session:
            repository = PersistedPlanExecutionRepository(session)
            claimed = repository.claim_jobs(
                owner="worker-a", lease_seconds=60, limit=2, now=BASE
            )
            session.commit()

            assert set(claimed) == {f"{prefix}-exec-0", f"{prefix}-exec-1"}
            assert repository.last_claim_traceparents == {
                f"{prefix}-exec-0": traceparent,
                f"{prefix}-exec-1": None,
            }
            assert set(repository.last_claim_traceparents) == set(
                repository.last_claim_tokens
            )

            assert repository.claim_jobs(
                owner="worker-b", lease_seconds=60, limit=2, now=BASE
            ) == []
            session.commit()

            assert repository.last_claim_traceparents == {}

        with Session(engine) as session:
            stored = session.get(PersistedPlanExecution, f"{prefix}-exec-0")
            assert stored.traceparent == traceparent
    finally:
        _cleanup(engine, prefix)
