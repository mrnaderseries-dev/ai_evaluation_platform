from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from ai_eval_platform.entrypoints import health
from ai_eval_platform.infrastructure.config import (
    RuntimeConfigurationError,
    load_worker_lease_settings,
)
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.release import (
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.release.domain import LiveLeaseRefusal
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.release.matrix import (
    ComponentKind,
    ExpectedComponent,
)
from ai_eval_platform.storage.models import PersistedPlanExecution
from ai_eval_platform.storage.repositories import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_PENDING,
    PersistedEvaluationPlanRepository,
    PersistedPlanExecutionRepository,
)
from ai_eval_platform.worker.evaluation_worker import (
    EvaluationWorker,
    _is_live_lease_refusal,
)

from tests.release.conftest import (  # noqa: F401
    engine,
    plan,
    seeded,
    session_factory,
)
from tests.release.test_release_slice import correct_answers

BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
CI_COMPONENT = ExpectedComponent(
    component_id="ci_cd:build",
    kind=ComponentKind.CI_CD,
    required=False,
    description="A CI build recorded outside the evaluation runs.",
)


def test_claim_jobs_increments_the_fencing_token_on_each_claim(session_factory, seeded, plan):
    execution_id = "exec-claim-token"
    with session_factory() as session:
        PersistedPlanExecutionRepository(session).create(
            PersistedPlanExecution(
                execution_id=execution_id,
                plan_id=plan.plan_id,
                status=JOB_STATUS_PENDING,
                evaluation_run_ids=[],
            )
        )

    with session_factory() as session:
        repository = PersistedPlanExecutionRepository(session)
        assert repository.claim_jobs(
            owner="worker-a", lease_seconds=60, limit=1, now=BASE
        ) == [execution_id]
        assert repository.last_claim_tokens == {execution_id: 1}

    later = BASE + timedelta(minutes=5)
    with session_factory() as session:
        repository = PersistedPlanExecutionRepository(session)
        assert repository.claim_jobs(
            owner="worker-b", lease_seconds=60, limit=1, now=later
        ) == [execution_id]
        assert repository.last_claim_tokens == {execution_id: 2}

    with session_factory() as session:
        row = session.get(PersistedPlanExecution, execution_id)
        assert row is not None
        assert row.lease_owner == "worker-b"
        assert row.lease_token == 2


def test_a_stale_worker_cannot_complete_an_attempt_it_no_longer_owns(
    session_factory, seeded, plan
):
    class TakingOverExecutor:
        def execute(self, *, plan, execution_id, session_factory):
            with session_factory() as session:
                row = session.get(PersistedPlanExecution, execution_id)
                assert row is not None
                row.lease_owner = "worker-b"
                row.lease_expires_at = BASE + timedelta(minutes=5)
                row.lease_token = int(row.lease_token or 0) + 1
            return FixtureAgentExecutor(answers=correct_answers()).execute(
                plan=plan,
                execution_id=execution_id,
                session_factory=session_factory,
            )

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=TakingOverExecutor(),
        lease_owner="worker-a",
        clock=lambda: BASE,
    )
    service.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError, match="cannot complete"):
        service.execute_plan(plan.plan_id, idempotency_key="stale-complete")

    with session_factory() as session:
        row = session.query(PersistedPlanExecution).one()
        assert row.status == "running"
        assert row.lease_owner == "worker-b"
        assert row.lease_token == 2


def test_a_stale_worker_failure_does_not_overwrite_the_new_owner(
    session_factory, seeded, plan
):
    class TakingOverThenFailingExecutor:
        def execute(self, *, plan, execution_id, session_factory):
            with session_factory() as session:
                row = session.get(PersistedPlanExecution, execution_id)
                assert row is not None
                row.lease_owner = "worker-b"
                row.lease_expires_at = BASE + timedelta(minutes=5)
                row.lease_token = int(row.lease_token or 0) + 1
            raise RuntimeError("stale worker crashed")

    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=TakingOverThenFailingExecutor(),
        lease_owner="worker-a",
        clock=lambda: BASE,
    )
    service.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError, match="stale worker crashed"):
        service.execute_plan(plan.plan_id, idempotency_key="stale-failure")

    with session_factory() as session:
        row = session.query(PersistedPlanExecution).one()
        assert row.status == "running"
        assert row.lease_owner == "worker-b"
        assert row.lease_token == 2
        assert row.error_type is None
        plan_row = PersistedEvaluationPlanRepository(session).get_required(
            plan.plan_id
        )
        assert plan_row.status == "executing"


def test_a_worker_holding_an_old_token_cannot_record_or_renew(
    session_factory, seeded, plan
):
    outcomes: dict[str, str] = {}

    class InspectorExecutor:
        service: ReleaseEvaluationService

        def execute(self, *, plan, execution_id, session_factory):
            with session_factory() as session:
                row = session.get(PersistedPlanExecution, execution_id)
                assert row is not None
                row.lease_token = 99

            for name, call in (
                (
                    "runs",
                    lambda: self.service.record_evaluation_run_ids(
                        execution_id=execution_id, run_ids=("run-1",)
                    ),
                ),
                (
                    "component",
                    lambda: self.service.record_component_result(
                        execution_id=execution_id,
                        component_id=CI_COMPONENT.component_id,
                        status="succeeded",
                        result_ref="ci-build-1",
                    ),
                ),
                ("renew", lambda: self.service.renew_lease(execution_id)),
            ):
                try:
                    call()
                except Exception as exc:
                    outcomes[name] = str(exc)
                else:
                    outcomes[name] = "accepted"

            return FixtureAgentExecutor(answers=correct_answers()).execute(
                plan=plan,
                execution_id=execution_id,
                session_factory=session_factory,
            )

    executor = InspectorExecutor()
    service = ReleaseEvaluationService(
        session_factory=session_factory,
        executor=executor,
        lease_owner="worker-a",
        clock=lambda: BASE,
        extra_required_components=(CI_COMPONENT,),
    )
    executor.service = service
    service.persist_plan(plan)

    with pytest.raises(ReleaseExecutionError, match="cannot complete"):
        service.execute_plan(plan.plan_id, idempotency_key="old-token")

    assert "cannot record evaluation runs" in outcomes["runs"]
    assert "cannot record component" in outcomes["component"]
    assert "cannot renew" in outcomes["renew"]


class _FailingService:
    def __init__(self, session_factory, *, steal_token: int | None = None) -> None:
        self._session_factory = session_factory
        self._steal_token = steal_token

    def renew_lease(self, execution_id: str) -> datetime:
        return datetime.now(timezone.utc)

    def execute(self, execution_id: str) -> Any:
        if self._steal_token is not None:
            with self._session_factory() as session:
                row = session.get(PersistedPlanExecution, execution_id)
                assert row is not None
                row.lease_token = self._steal_token
        raise RuntimeError("transient failure")


def _seed_plan(factory, plan_id: str) -> None:
    from ai_eval_platform.storage.models import PersistedEvaluationPlan

    with factory() as session:
        session.add(
            PersistedEvaluationPlan(
                plan_id=plan_id,
                agent_id="agent-1",
                agent_type="agentic_rag",
                from_agent_version_id="v1",
                to_agent_version_id="v2",
                change_id=f"change-{plan_id}",
                strategy_name="agentic_rag",
                strategy_version="1",
                policy_version="policy-1",
                content_hash="hash",
                plan_payload={},
            )
        )


def _seed_job(
    factory,
    *,
    plan_id: str,
    execution_id: str,
    max_attempts: int = 3,
) -> None:
    with factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id=execution_id,
                plan_id=plan_id,
                status=JOB_STATUS_PENDING,
                max_attempts=max_attempts,
                evaluation_run_ids=[],
            )
        )


def test_a_worker_with_a_stale_token_does_not_consume_retry_budget(
    session_factory,
):
    _seed_plan(session_factory, "plan-stale-token")
    _seed_job(
        session_factory,
        plan_id="plan-stale-token",
        execution_id="exec-stale-token",
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=_FailingService(session_factory, steal_token=7),
        clock=lambda: BASE,
        retry_delay_seconds=0.0,
    )

    report = worker.run_once()

    assert report.skipped == 1
    with session_factory() as session:
        row = session.get(PersistedPlanExecution, "exec-stale-token")
        assert row is not None
        assert row.attempt_count == 0
        assert row.status == JOB_STATUS_PENDING


class _HeartbeatService:
    def __init__(self, session_factory) -> None:
        self._session_factory = session_factory
        self.renewed = threading.Event()
        self.renewed_calls = 0

    def execute(self, execution_id: str) -> Any:
        assert self.renewed.wait(timeout=2.0)
        with self._session_factory() as session:
            row = session.get(PersistedPlanExecution, execution_id)
            assert row is not None
            row.status = JOB_STATUS_COMPLETED
            row.completed_at = BASE
            row.lease_owner = None
            row.lease_expires_at = None
        return object()

    def renew_lease(self, execution_id: str) -> datetime:
        self.renewed_calls += 1
        self.renewed.set()
        return BASE


def test_the_worker_renews_its_lease_while_an_attempt_runs(session_factory):
    _seed_plan(session_factory, "plan-heartbeat")
    _seed_job(
        session_factory,
        plan_id="plan-heartbeat",
        execution_id="exec-heartbeat",
    )
    service = _HeartbeatService(session_factory)
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=service,
        clock=lambda: BASE,
        lease_seconds=60.0,
        lease_renew_seconds=0.01,
    )

    report = worker.run_once()

    assert report.completed == 1
    assert service.renewed_calls >= 1
    calls_after = service.renewed_calls
    time.sleep(0.05)
    assert service.renewed_calls == calls_after


class _RenewalThenFailureHeartbeatService:
    def __init__(self, session_factory) -> None:
        self._session_factory = session_factory
        self.renewed = threading.Event()
        self.renewed_calls = 0

    def execute(self, execution_id: str) -> Any:
        assert self.renewed.wait(timeout=2.0)
        raise RuntimeError("permanent failure")

    def renew_lease(self, execution_id: str) -> datetime:
        self.renewed_calls += 1
        self.renewed.set()
        return BASE


def test_a_failed_attempt_stops_renewal_and_records_failure(
    session_factory,
):
    _seed_plan(session_factory, "plan-heartbeat-fail")
    _seed_job(
        session_factory,
        plan_id="plan-heartbeat-fail",
        execution_id="exec-heartbeat-fail",
        max_attempts=1,
    )
    service = _RenewalThenFailureHeartbeatService(session_factory)
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=service,
        clock=lambda: BASE,
        lease_seconds=60.0,
        lease_renew_seconds=0.01,
        retry_delay_seconds=0.0,
    )

    report = worker.run_once()

    assert report.failed == 1
    calls_after = service.renewed_calls
    time.sleep(0.05)
    assert service.renewed_calls == calls_after
    with session_factory() as session:
        row = session.get(PersistedPlanExecution, "exec-heartbeat-fail")
        assert row is not None
        assert row.status == JOB_STATUS_FAILED
        assert row.attempt_count == 1


def test_live_lease_refusal_is_classified_by_type_not_message():
    assert _is_live_lease_refusal(LiveLeaseRefusal("held elsewhere"))
    assert not _is_live_lease_refusal(RuntimeError("execution is running under a live lease"))


def test_worker_adopts_the_configured_trigger_owner(session_factory):
    service = ApiTriggerService(
        session_factory=session_factory,
        invoker=object(),
        evaluators=(),
        lease_owner="worker-shared-owner",
    )
    worker = EvaluationWorker(
        session_factory=session_factory,
        service=service,
    )

    assert service.lease_owner == "worker-shared-owner"
    assert worker.owner == "worker-shared-owner"


def test_worker_lease_settings_defaults_and_validation():
    defaults = load_worker_lease_settings({})
    assert defaults.lease_seconds == 120.0
    assert defaults.lease_renew_seconds == 40.0

    configured = load_worker_lease_settings(
        {
            "AI_EVAL_WORKER_LEASE_SECONDS": "45",
            "AI_EVAL_WORKER_LEASE_RENEW_SECONDS": "15",
        }
    )
    assert configured.lease_seconds == 45.0
    assert configured.lease_renew_seconds == 15.0

    marker = "secret-not-a-number"
    with pytest.raises(RuntimeConfigurationError) as invalid:
        load_worker_lease_settings(
            {"AI_EVAL_WORKER_LEASE_SECONDS": marker}
        )
    assert "AI_EVAL_WORKER_LEASE_SECONDS" in str(invalid.value)
    assert marker not in str(invalid.value)

    with pytest.raises(RuntimeConfigurationError, match="AI_EVAL_WORKER_LEASE_SECONDS"):
        load_worker_lease_settings({"AI_EVAL_WORKER_LEASE_SECONDS": "0"})

    with pytest.raises(RuntimeConfigurationError, match="must be less than"):
        load_worker_lease_settings(
            {
                "AI_EVAL_WORKER_LEASE_SECONDS": "30",
                "AI_EVAL_WORKER_LEASE_RENEW_SECONDS": "30",
            }
        )


def test_health_rejects_invalid_worker_lease_configuration_without_echoing_it(
    monkeypatch, capsys
):
    marker = "not-a-number-secret"
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setenv("AI_EVAL_AGENT_URL", "https://agent.example/evaluate")
    monkeypatch.setenv("AI_EVAL_WORKER_LEASE_SECONDS", marker)

    code = health.run_one("evaluation-worker")

    output = capsys.readouterr().out
    assert code == 1
    assert "AI_EVAL_WORKER_LEASE_SECONDS" in output
    assert marker not in output

