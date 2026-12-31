from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.run_lifecycle import (
    WORKER_PRODUCER,
    close_lost_runs,
    envelope,
    started_event_id,
    store,
)
from ai_eval_platform.schemas.events.common import EvidenceBasis
from ai_eval_platform.storage.event_order import order_events
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    Event,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    Run,
)
from ai_eval_platform.storage.repositories import PersistedPlanExecutionRepository
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.evaluation.repeat_support import declare
from tests.integration.crashing_executor import READY_LINE, URL_VARIABLE
from tests.integration.postgres_support import (
    SessionFactory,
    apply_migrations,
    fresh_database,
    requires_postgres,
)
from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION
from tests.worker.test_evaluation_worker import JobService

pytestmark = requires_postgres

REPO = Path(__file__).resolve().parents[2]
AGENT_ID = "agent-1"
EXECUTION_ID = "exec-crash"


@pytest.fixture()
def database():
    with fresh_database("ai_eval_crash") as url:
        apply_migrations(url)
        factory = SessionFactory(url)
        try:
            yield url, factory
        finally:
            factory.dispose()


def _seed(factory, lease_end: datetime) -> None:
    with factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Executor Agent"))
        session.flush()
        for version in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(
                AgentVersion(
                    agent_version_id=version, agent_id=AGENT_ID, version=version
                )
            )
        session.add(Dataset(dataset_id="ds", name="Golden Set"))
        session.flush()
        session.add(
            DatasetVersion(
                dataset_version_id="ds-1", dataset_id="ds", version="1", case_count=2
            )
        )
        session.flush()
        for case_id, question, expected in (
            ("case-1", "What is 2 + 2?", "4"),
            ("case-2", "What is 3 + 3?", "6"),
        ):
            session.add(
                EvaluationCase(
                    case_id=case_id,
                    dataset_version_id="ds-1",
                    external_case_id=case_id,
                    question=question,
                    expected_answer=expected,
                )
            )
        session.flush()
        finalize_dataset_version(session, "ds-1")
        session.add(
            PersistedEvaluationPlan(
                plan_id="persisted-crash",
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                from_agent_version_id=BASELINE_VERSION,
                to_agent_version_id=CANDIDATE_VERSION,
                change_id="change-crash",
                strategy_name="agentic_rag",
                strategy_version="1",
                policy_version="policy-1",
                content_hash="hash",
                plan_payload={},
            )
        )
        session.flush()
        session.add(
            PersistedPlanExecution(
                execution_id=EXECUTION_ID,
                plan_id="persisted-crash",
                status="running",
                attempt_count=0,
                max_attempts=3,
                lease_owner="crashing-worker",
                lease_expires_at=lease_end,
                lease_token=1,
                evaluation_run_ids=[],
            )
        )


def _seed_harmless(factory, lease_end: datetime) -> None:
    _seed(factory, lease_end)
    declare(factory, versions=(BASELINE_VERSION, CANDIDATE_VERSION))


def _worker(factory, owner: str, at: datetime) -> EvaluationWorker:
    return EvaluationWorker(
        session_factory=factory,
        service=JobService(factory),
        clock=lambda: at,
        owner=owner,
    )


def _runs(factory) -> list[Run]:
    with factory() as session:
        return list(session.scalars(select(Run)))


def _events(factory, run_id: str):
    with factory() as session:
        return order_events(
            session.scalars(select(Event).where(Event.run_id == run_id))
        ).events


def _lapse(factory, at: datetime) -> None:
    with factory() as session:
        row = session.get(PersistedPlanExecution, EXECUTION_ID)
        row.status = "running"
        row.lease_expires_at = at
        session.commit()


def test_a_worker_killed_during_the_agent_call_is_closed_by_the_takeover(database):
    url, factory = database
    lease_end = datetime.now(timezone.utc) + timedelta(minutes=30)
    _seed_harmless(factory, lease_end)

    child = subprocess.Popen(
        [sys.executable, "-m", "tests.integration.crashing_executor", EXECUTION_ID],
        cwd=REPO,
        env={**os.environ, URL_VARIABLE: url},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = child.stdout.readline()
        if line.strip() != READY_LINE:
            child.wait(timeout=60)
            pytest.fail(f"executor did not reach the agent: {child.stderr.read()}")
        child.kill()
        child.wait(timeout=60)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=60)

    assert child.returncode != 0
    (run,) = _runs(factory)
    assert run.status == "running"
    assert run.metadata_json["evaluation_execution_id"] == EXECUTION_ID
    assert [
        (e.event_type, e.producer_id, e.sequence_number)
        for e in _events(factory, run.run_id)
    ] == [("run_started", WORKER_PRODUCER, 1)]

    assert _worker(factory, "observer", lease_end - timedelta(minutes=1)).claim() == ()
    assert _runs(factory)[0].status == "running"

    taken = _worker(factory, "next-worker", lease_end + timedelta(seconds=1)).claim()
    assert taken == (EXECUTION_ID,)

    (run,) = _runs(factory)
    assert run.status == "failed"
    assert run.completeness == "UNKNOWN"
    events = _events(factory, run.run_id)
    assert [(e.event_type, e.sequence_number) for e in events] == [
        ("run_started", 1),
        ("run_failed", 2),
    ]
    assert events[-1].payload == {"stop_reason": "WORKER_LOST"}

    _lapse(factory, lease_end + timedelta(minutes=1))
    assert _worker(factory, "third-worker", lease_end + timedelta(minutes=2)).claim() == (
        EXECUTION_ID,
    )
    assert [e.event_type for e in _events(factory, run.run_id)] == [
        "run_started",
        "run_failed",
    ]


def _open_run(factory) -> str:
    started = datetime.now(timezone.utc) - timedelta(minutes=5)
    with factory() as session:
        session.add(
            Run(
                run_id="run-open",
                agent_id=AGENT_ID,
                agent_version_id=BASELINE_VERSION,
                status="running",
                started_at=started,
                metadata_json={"evaluation_execution_id": EXECUTION_ID},
            )
        )
        session.flush()
        store(
            session,
            envelope(
                event_id=started_event_id("run-open"),
                run_id="run-open",
                event_type="run_started",
                occurred_at=started,
                payload={},
                producer_id=WORKER_PRODUCER,
                evidence_basis=EvidenceBasis.OBSERVED,
                system_id="ai-eval-platform",
                system_version=BASELINE_VERSION,
                sequence_number=1,
            ),
        )
    return "run-open"


def test_two_concurrent_takeovers_close_a_lost_run_once(database):
    url, factory = database
    lease_end = datetime.now(timezone.utc) - timedelta(minutes=1)
    _seed_harmless(factory, lease_end)
    run_id = _open_run(factory)
    barrier = threading.Barrier(2, timeout=30)
    results: list[tuple[str, ...]] = []
    errors: list[BaseException] = []
    sessions = [SessionFactory(url), SessionFactory(url)]

    def take_over(index: int) -> None:
        try:
            with sessions[index]() as session:
                session.execute(select(Run.run_id).where(Run.run_id == run_id)).all()
                barrier.wait()
                results.append(
                    close_lost_runs(
                        session, [EXECUTION_ID], now=datetime.now(timezone.utc)
                    )
                )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=take_over, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=90)
    for item in sessions:
        item.dispose()

    assert errors == []
    assert sorted(results) == [(), (run_id,)]
    finals = [e for e in _events(factory, run_id) if e.event_type == "run_failed"]
    assert len(finals) == 1


def test_two_workers_claiming_a_lapsed_job_at_once_close_its_run_once(
    database, monkeypatch
):
    url, factory = database
    lease_end = datetime.now(timezone.utc) - timedelta(minutes=1)
    _seed_harmless(factory, lease_end)
    run_id = _open_run(factory)
    barrier = threading.Barrier(2, timeout=30)
    original = PersistedPlanExecutionRepository.claim_jobs

    def claim_together(repository, **kwargs):
        barrier.wait()
        return original(repository, **kwargs)

    monkeypatch.setattr(PersistedPlanExecutionRepository, "claim_jobs", claim_together)
    claimed: list[tuple[str, ...]] = []
    errors: list[BaseException] = []
    factories = [SessionFactory(url), SessionFactory(url)]

    def claim(index: int) -> None:
        try:
            claimed.append(
                _worker(factories[index], f"worker-{index}", datetime.now(timezone.utc)).claim()
            )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=claim, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=90)
    for item in factories:
        item.dispose()

    assert errors == []
    assert sorted(claimed) == [(), (EXECUTION_ID,)]
    finals = [e for e in _events(factory, run_id) if e.event_type == "run_failed"]
    assert len(finals) == 1
    with factory() as session:
        assert session.get(Run, run_id).status == "failed"
