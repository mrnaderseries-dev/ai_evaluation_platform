"""Instrumentation overhead, reported rather than gating CI on tight targets."""

from __future__ import annotations

import statistics
import time
import timeit
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_eval_platform.api.observability import ObservabilityMiddleware
from ai_eval_platform.observability.logging import redact_text
from ai_eval_platform.observability.metrics import (
    record_http_request,
    record_job_outcome,
)
from ai_eval_platform.storage.models import (
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    utc_now,
)
from ai_eval_platform.storage.repositories import JOB_STATUS_COMPLETED
from ai_eval_platform.worker import evaluation_worker
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

pytestmark = pytest.mark.benchmark
BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _ns_per_call(callable_, *, number: int) -> float:
    return timeit.timeit(callable_, number=number) / number * 1_000_000_000


def test_helper_overhead_is_reported_and_bounded():
    job_ns = _ns_per_call(
        lambda: record_job_outcome("completed", 0.01), number=20_000
    )
    http_ns = _ns_per_call(
        lambda: record_http_request(
            method="GET",
            route="/health/live",
            status=200,
            duration_seconds=0.001,
        ),
        number=20_000,
    )
    print(f"\nBENCH helper job_outcome={job_ns:.0f} ns/call")
    print(f"BENCH helper http_request={http_ns:.0f} ns/call")
    print(
        "BENCH helper target<20000ns "
        f"job={'PASS' if job_ns < 20_000 else 'MISS'} "
        f"http={'PASS' if http_ns < 20_000 else 'MISS'}"
    )

    assert job_ns < 1_000_000
    assert http_ns < 1_000_000


def test_redaction_overhead_is_reported():
    plain_ns = _ns_per_call(
        lambda: redact_text("evaluation job completed execution=exec-1"),
        number=20_000,
    )
    secret_ns = _ns_per_call(
        lambda: redact_text(
            "Authorization: Bearer secret-token api_key=secret-value "
            "postgresql://user:pass@host/db"
        ),
        number=5_000,
    )
    print(f"\nBENCH redact plain={plain_ns:.0f} ns/call")
    print(f"BENCH redact secret={secret_ns:.0f} ns/call")

    assert plain_ns < 1_000_000
    assert secret_ns < 1_000_000


def _plain_app() -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    return app


def _observed_app() -> FastAPI:
    app = _plain_app()
    app.add_middleware(ObservabilityMiddleware)
    return app


def _paired_rounds(*, iterations: int, rounds: int) -> list[float]:
    differences: list[float] = []

    with TestClient(_plain_app()) as plain, TestClient(_observed_app()) as observed:
        for _ in range(20):
            plain.get("/ping")
            observed.get("/ping")

        for index in range(rounds):
            first, second = (
                (plain, observed) if index % 2 == 0 else (observed, plain)
            )
            started = time.perf_counter()

            for _ in range(iterations):
                first.get("/ping")

            first_seconds = (time.perf_counter() - started) / iterations
            started = time.perf_counter()

            for _ in range(iterations):
                second.get("/ping")

            second_seconds = (time.perf_counter() - started) / iterations
            differences.append(
                (second_seconds - first_seconds)
                if index % 2 == 0
                else (first_seconds - second_seconds)
            )

    return differences


def test_http_middleware_overhead_is_reported_and_bounded():
    added = statistics.median(
        _paired_rounds(iterations=150, rounds=9)
    )
    added_ns = added * 1_000_000_000
    print(f"\nBENCH middleware added={added_ns:.0f} ns/request")
    print(
        "BENCH middleware target<1000000ns "
        f"{'PASS' if added_ns < 1_000_000 else 'MISS'}"
    )

    assert added_ns < 1_000_000


class _Service:
    def __init__(self, factory) -> None:
        self._factory = factory

    def renew_lease(self, execution_id: str) -> datetime:
        return BASE

    def execute(self, execution_id: str) -> object:
        with self._factory() as session:
            row = session.get(PersistedPlanExecution, execution_id)
            row.status = JOB_STATUS_COMPLETED
            row.completed_at = utc_now()
            row.lease_owner = None
            row.lease_expires_at = None
        return object()


def _seed_batch(factory, plan_id: str, count: int) -> None:
    with factory() as session:
        for index in range(count):
            job_plan_id = f"{plan_id}-{index}"
            session.add(
                PersistedEvaluationPlan(
                    plan_id=job_plan_id,
                    agent_id="agent-1",
                    agent_type="agentic_rag",
                    from_agent_version_id="v1",
                    to_agent_version_id="v2",
                    change_id=f"change-{job_plan_id}",
                    strategy_name="agentic_rag",
                    strategy_version="1",
                    policy_version="policy-1",
                    content_hash="hash",
                    plan_payload={},
                )
            )
            session.add(
                PersistedPlanExecution(
                    execution_id=job_plan_id,
                    plan_id=job_plan_id,
                    status="pending",
                    attempt_count=0,
                    max_attempts=3,
                    evaluation_run_ids=[],
                )
            )


def _run_batch(factory, count: int) -> float:
    worker = EvaluationWorker(
        session_factory=factory,
        service=_Service(factory),
        clock=lambda: BASE,
    )
    started = time.perf_counter()
    report = worker.run_once(limit=count)
    elapsed = time.perf_counter() - started

    assert report.completed == count
    return elapsed / count


def test_worker_metrics_overhead_is_reported(
    session_factory, monkeypatch
):
    count = 15
    _seed_batch(session_factory, "plan-bench-metrics", count)
    with_metrics = _run_batch(session_factory, count)

    _seed_batch(session_factory, "plan-bench-noop", count)

    for name in (
        "record_job_claimed",
        "record_job_outcome",
        "record_job_retry",
        "record_job_failure",
        "record_lease_expiration",
        "record_lease_reclaim",
        "record_lease_lost",
    ):
        monkeypatch.setattr(evaluation_worker, name, lambda *a, **k: None)

    without_metrics = _run_batch(session_factory, count)

    print(f"\nBENCH worker with_metrics={with_metrics * 1e6:.0f} us/job")
    print(f"BENCH worker without_metrics={without_metrics * 1e6:.0f} us/job")
    print(
        f"BENCH worker added="
        f"{(with_metrics - without_metrics) * 1e6:.0f} us/job"
    )

    assert with_metrics < 0.05
    assert without_metrics < 0.05
