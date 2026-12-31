from __future__ import annotations

import os
import sys
import threading
import time
from typing import Any

from ai_eval_platform.evaluation.agent_failure import AgentFailureCode, FailedRequest, ReachedAgent
from ai_eval_platform.evaluation.plan_executor import AgentAnswer
from ai_eval_platform.orchestration.api_trigger import ApiTriggerService
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.integration.postgres_support import SessionFactory
from tests.release.semantics4_support import Invoker, evaluators

URL_VARIABLE = "STUCK_JOB_DATABASE_URL"
READY_LINE = "FAILED WRITTEN"


def never_reached(message: str) -> RuntimeError:
    error = RuntimeError(message)
    setattr(error, "failed_request", FailedRequest(AgentFailureCode.CONNECTION_FAILED, None, ReachedAgent.NO))
    return error


class FailingInvoker:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.asked = 0

    def invoke(self, **request: Any) -> AgentAnswer:
        self.asked += 1
        if self.kind == "HANG":
            return self._answer_once_then_hang(request)
        if self.kind == "STEP_LIMIT":
            return AgentAnswer(content="", stop_reason="STEP_LIMIT")
        if self.kind == "CLAIMED":
            return AgentAnswer(content="", claimed_stop_code="MODEL_UNAVAILABLE")
        raise never_reached("the agent is broken")

    def _answer_once_then_hang(self, request: dict[str, Any]) -> AgentAnswer:
        if self.asked > 1:
            print(READY_LINE, flush=True)
            time.sleep(600)
        return Invoker().invoke(**request)


def trigger(factory: Any, invoker: Any, owner: str) -> ApiTriggerService:
    return ApiTriggerService(
        session_factory=factory, invoker=invoker, evaluators=evaluators(), lease_owner=owner
    )


class AfterFailure:
    def __init__(self, service: ApiTriggerService, react: Any) -> None:
        self.service = service
        self.lease_owner = service.lease_owner
        self.react = react
        self.over = threading.Event()
        self.renewal_failed = threading.Event()

    def execute(self, execution_id: str) -> Any:
        try:
            return self.service.execute(execution_id)
        except Exception:
            self.over.set()
            self.react(self)
            raise

    def renew_lease(self, execution_id: str) -> Any:
        self.over.wait(timeout=60)
        try:
            return self.service.renew_lease(execution_id)
        except Exception:
            self.renewal_failed.set()
            raise


def healthy_worker(factory: Any, owner: str, clock: Any) -> EvaluationWorker:
    return EvaluationWorker(session_factory=factory, service=trigger(factory, Invoker(), owner), clock=clock)


def _report_and_hang(_service: AfterFailure | None) -> None:
    print(READY_LINE, flush=True)
    time.sleep(600)


class HangsBeforeAsking:
    def resume(self, **_options: Any) -> list[str]:
        _report_and_hang(None)
        return []


def _dies_before_asking(factory: Any) -> None:
    service = trigger(factory, FailingInvoker("ERROR"), "dying-worker")
    service._release._executor = HangsBeforeAsking()
    EvaluationWorker(session_factory=factory, service=service).run_once()


def main(kind: str) -> None:
    factory = SessionFactory(os.environ[URL_VARIABLE])
    if kind == "BEFORE":
        _dies_before_asking(factory)
        return
    service = AfterFailure(trigger(factory, FailingInvoker(kind), "dying-worker"), _report_and_hang)
    EvaluationWorker(session_factory=factory, service=service).run_once()


if __name__ == "__main__":
    main(sys.argv[1])
