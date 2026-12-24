from __future__ import annotations

import time

import pytest

from ai_eval_platform.entrypoints.evaluation_worker import compose_evaluation_worker
from ai_eval_platform.evaluation.plan_executor import AgentAnswer
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.storage.models import PersistedPlanExecution

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    build_plan,
    engine,
    seeded,
    session_factory,
)


class _RenewalProbeInvoker:
    def __init__(self, session_factory, execution_ids: list[str]) -> None:
        self._session_factory = session_factory
        self._execution_ids = execution_ids
        self.calls = 0
        self.renewed = False

    def invoke(
        self,
        *,
        agent_id: str,
        agent_version_id: str,
        agent_version: str,
        question: str,
    ) -> AgentAnswer:
        self.calls += 1

        with self._session_factory() as session:
            row = session.get(PersistedPlanExecution, self._execution_ids[0])
            initial = row.lease_expires_at

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with self._session_factory() as session:
                row = session.get(PersistedPlanExecution, self._execution_ids[0])
                current = row.lease_expires_at

            if current is not None and initial is not None and current > initial:
                self.renewed = True
                break

            time.sleep(0.02)

        raise RuntimeError("attempt stopped after lease renewal probe")


def test_composed_worker_starts_a_lease_renewal_heartbeat(
    session_factory, seeded, monkeypatch
):
    monkeypatch.setenv("AI_EVAL_LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("AI_EVAL_JUDGE_MODEL", "stub-judge")
    execution_ids: list[str] = []
    invoker = _RenewalProbeInvoker(session_factory, execution_ids)
    worker = compose_evaluation_worker(
        session_factory=session_factory,
        invoker=invoker,
        lease_seconds=60.0,
        lease_renew_seconds=0.2,
        idle_seconds=0.01,
    )
    service = worker.service
    assert isinstance(service, ApiTriggerService)

    started = service.begin(build_plan())
    execution_ids.append(started.execution_id)
    report = worker.run_once()

    assert report.claimed == (started.execution_id,)
    assert invoker.calls >= 1
    assert invoker.renewed


def test_composed_worker_rejects_a_service_without_renew_lease(
    session_factory, monkeypatch
):
    monkeypatch.delattr(ApiTriggerService, "renew_lease")

    with pytest.raises(TypeError, match="renew_lease"):
        compose_evaluation_worker(
            session_factory=session_factory,
            invoker=object(),
            lease_seconds=60.0,
            lease_renew_seconds=20.0,
            idle_seconds=0.01,
        )
