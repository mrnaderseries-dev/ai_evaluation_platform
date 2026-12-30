from __future__ import annotations

import os
import sys

from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.worker.evaluation_worker import EvaluationWorker

from tests.integration.postgres_support import SessionFactory
from tests.worker.dying_worker import URL_VARIABLE, trigger


def main(agent_url: str) -> None:
    factory = SessionFactory(os.environ[URL_VARIABLE])
    service = trigger(factory, HttpAgentInvoker(url=agent_url), "dying-worker")
    EvaluationWorker(session_factory=factory, service=service).run_once()


if __name__ == "__main__":
    main(sys.argv[1])
