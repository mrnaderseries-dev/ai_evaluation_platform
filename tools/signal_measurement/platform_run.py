from __future__ import annotations

import json
import queue
import subprocess
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.engines.http_invoker import HttpAgentInvoker
from ai_eval_platform.evaluation.plan_executor import EvaluationPlanExecutor
from ai_eval_platform.monitoring.behavior import RunProfile, RunReport, Visibility, evaluate_run
from ai_eval_platform.monitoring.behavior.from_events import MappingError, from_events
from ai_eval_platform.planning.domain import EvaluationPlan, EvaluationRequirement
from ai_eval_platform.storage.models import Agent, AgentVersion, Base, Dataset, DatasetVersion, EvaluationCase, Event, Run

AGENT_ID = "shop-agent"
VERSION_ID = "shop-agent-v1"
METRIC = "tool_usage"
START_TIMEOUT_SECONDS = 60
LISTENING = " listening on "


class AgentStartError(Exception):
    pass


class AgentStopError(Exception):
    pass


@contextmanager
def agent_process(command: Sequence[str], cwd: Path, log: Path) -> Iterator[str]:
    with log.open("wb") as errors:
        process = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=errors)
        lines: queue.Queue[bytes] = queue.Queue()

        def read_until_exit() -> None:
            for line in process.stdout:
                lines.put(line)

            lines.put(b"")

        reader = threading.Thread(target=read_until_exit, daemon=True)
        reader.start()

        try:
            try:
                line = lines.get(timeout=START_TIMEOUT_SECONDS).decode("utf-8").strip()
            except queue.Empty:
                raise AgentStartError("The agent did not start in time.") from None

            if LISTENING not in line:
                raise AgentStartError(f"The agent did not report its address; see {log}.")

            yield line.split(LISTENING, 1)[1]
        finally:
            process.terminate()
            process.wait(timeout=30)
            reader.join(timeout=30)

            if reader.is_alive():
                raise AgentStopError("The agent did not stop.")

            process.stdout.close()


@dataclass(frozen=True)
class StoredRun:
    run_id: str
    events: tuple[Event, ...]


class PlatformRunner:
    def __init__(self, database: Path) -> None:
        self._engine = create_engine(
            f"sqlite+pysqlite:///{database.as_posix()}", future=True, connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(self._engine)

        with self._session() as session:
            session.add(Agent(agent_id=AGENT_ID, name="Shop agent"))
            session.add(AgentVersion(agent_version_id=VERSION_ID, agent_id=AGENT_ID, version="1.0.0"))
            session.add(Dataset(dataset_id="signal-measurement", name="Signal measurement"))

    def close(self) -> None:
        self._engine.dispose()

    @contextmanager
    def _session(self) -> Iterator[Session]:
        with Session(self._engine, autoflush=False, expire_on_commit=False) as session, session.begin():
            yield session

    def execute(self, url: str, name: str, question: str) -> StoredRun:
        with self._session() as session:
            session.add(DatasetVersion(dataset_version_id=name, dataset_id="signal-measurement", version=name, case_count=1))
            session.add(EvaluationCase(case_id=name, dataset_version_id=name, external_case_id=name, question=question))
            session.flush()
            finalize_dataset_version(session, name)

        plan = EvaluationPlan(
            plan_id=f"plan-{name}",
            agent_id=AGENT_ID,
            agent_type="tool_agent",
            from_agent_version_id=VERSION_ID,
            to_agent_version_id=VERSION_ID,
            requirements=(
                EvaluationRequirement(
                    requirement_id="tools",
                    requirement_type="tool_usage",
                    reason_refs=("baseline:signal-measurement",),
                    required_metrics=(METRIC,),
                ),
            ),
            selected_dataset_version_ids=(name,),
            strategy_name="signal-measurement",
            strategy_version="1",
            policy_version="signal-measurement",
        )
        EvaluationPlanExecutor(invoker=HttpAgentInvoker(url=url)).execute(
            plan=plan, execution_id=f"execution-{name}", session_factory=self._session
        )

        with self._session() as session:
            runs = [
                run
                for run in session.scalars(select(Run))
                if (run.metadata_json or {}).get("evaluation_execution_id") == f"execution-{name}"
            ]
            (run,) = runs
            events = tuple(session.scalars(select(Event).where(Event.run_id == run.run_id)))
            return StoredRun(run.run_id, events)


def measure_signals(stored: StoredRun, profile: RunProfile, visibility: Visibility, rules: Any = None) -> RunReport:
    mapped = from_events(stored.events, profile=profile, visibility=visibility)

    if mapped.limitations or mapped.unmapped_event_ids:
        raise MappingError("MAPPER_LIMITATIONS")

    return evaluate_run(mapped.run_input, rules=rules)


def without_run_id(document: Any, run_id: str) -> Any:
    return json.loads(json.dumps(document, sort_keys=True).replace(run_id, "RUN"))
