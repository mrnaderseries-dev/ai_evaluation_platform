from __future__ import annotations

import hashlib
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import Dataset, DatasetVersion, EvaluationCase, User
from ai_eval_platform.tenancy.service import TenancyService

from tools.agent_address import wait_for_address

REPOSITORY = Path(__file__).resolve().parents[2]
SHOP_AGENT = REPOSITORY / "examples" / "shop_agent"
IMAGE = "postgres:17"
MIGRATION_SECONDS = 600
CONTAINER_PREFIX = "aep-5f-pg-"
OWNER_PORT = 8765
START_SECONDS = 240
AGENT_ID = "shop-agent"
EXPORTED_SETS = {"default": SHOP_AGENT, "hard": SHOP_AGENT / "hard"}
LISTED_METRICS = ("answer_text", "expected_actions")
EXPORTED_METRICS = ("exact_match", *LISTED_METRICS)
DATASET_VERSION_ID = "shop-default-1"
DROPPED_PREFIXES = ("AI_EVAL_", "EVAL_", "OTEL_", "DB_", "KAFKA_", "OUTBOX_", "DATABASE_URL", "SHOP_AGENT_", "PYTHONSAFEPATH", "PYTHONPATH")
TOOLS = (
    {"name": "find_order", "effect": "READ"},
    {"name": "find_product", "effect": "READ"},
    {"name": "cancel_order", "effect": "WRITE"},
    {"name": "refund_order", "effect": "WRITE"},
)


class FullRunError(Exception):
    pass


def wait_for(description: str, check: Any, seconds: float = START_SECONDS, pause: float = 0.1) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(pause)
    raise FullRunError(f"{description} did not happen within {seconds:g} s.")


def free_port() -> int:
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        if port != OWNER_PORT:
            return port


def child_environment(**values: str) -> dict[str, str]:
    kept = {name: value for name, value in os.environ.items() if not name.upper().startswith(DROPPED_PREFIXES)}
    return {**kept, "PYTHONUTF8": "1", **values}


class Processes:
    def __init__(self, logs: Path) -> None:
        self._logs = logs
        self._running: list[subprocess.Popen[bytes]] = []
        logs.mkdir(parents=True, exist_ok=True)

    def start(self, name: str, command: list[str], *, cwd: Path, env: dict[str, str], pipe: bool = False):
        with (self._logs / f"{name}.log").open("wb") as log:
            process = subprocess.Popen(
                command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if pipe else log, stderr=log if pipe else subprocess.STDOUT,
            )
        self._running.append(process)
        return process

    @staticmethod
    def kill(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=30)

    def close(self) -> None:
        for process in reversed(self._running):
            self.kill(process)


def docker(*arguments: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(["docker", *arguments], capture_output=True, text=True, env=env, timeout=120)
    if done.returncode:
        raise FullRunError(f"docker {arguments[0]} failed: {done.stderr.strip()[:300]}")
    return done.stdout.strip()


class Postgres:
    def __init__(self, port: int, password: str) -> None:
        self._port = port
        self._password = password

    def url(self, database: str) -> str:
        return URL.create(
            "postgresql+psycopg", "postgres", self._password, "127.0.0.1", self._port, database
        ).render_as_string(hide_password=False)

    def answers(self) -> bool:
        engine = create_engine(self.url("postgres"))
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return True
        except Exception:
            return False
        finally:
            engine.dispose()

    def create(self, database: str, template: str = "template1") -> None:
        engine = create_engine(self.url("postgres"), isolation_level="AUTOCOMMIT")
        try:
            with engine.connect() as connection:
                connection.execute(text(f'CREATE DATABASE "{database}" TEMPLATE "{template}"'))
        finally:
            engine.dispose()


@contextmanager
def postgres() -> Iterator[Postgres]:
    password = secrets.token_hex(24)
    name = CONTAINER_PREFIX + secrets.token_hex(4)
    container = docker(
        "run", "-d", "--name", name, "--env", "POSTGRES_PASSWORD", "--publish", "127.0.0.1::5432",
        "--tmpfs", "/var/lib/postgresql/data", "--memory", "1g", IMAGE, "-c", "fsync=off",
        env={**os.environ, "POSTGRES_PASSWORD": password},
    )
    try:
        port = int(docker("port", container, "5432/tcp").splitlines()[0].rsplit(":", 1)[1])
        server = Postgres(port, password)
        wait_for("PostgreSQL", server.answers, pause=0.3)
        yield server
    finally:
        docker("rm", "--force", "--volumes", container)


def migrate(url: str, output: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "ai_eval_platform.entrypoints.migrate"], cwd=output,
        env=child_environment(DATABASE_URL=url), capture_output=True, text=True, timeout=MIGRATION_SECONDS,
    )
    (output / "migrate.log").write_text(done.stdout + done.stderr, encoding="utf-8")
    if done.returncode:
        raise FullRunError(f"The migration ended with exit code {done.returncode}; see migrate.log.")


def scripted_answers(folder: Path) -> dict[str, str]:
    return {
        script["question"]: call["arguments"]["answer"]
        for script in json.loads((folder / "scripts.json").read_text(encoding="utf-8"))
        for turn in script["turns"]
        for call in turn
        if call["tool"] == "final_answer"
    }


def shop_cases() -> list[dict[str, str]]:
    cases = json.loads((SHOP_AGENT / "cases.json").read_text(encoding="utf-8"))
    answers = scripted_answers(SHOP_AGENT)
    return [
        {"case_id": case["case_id"], "question": case["question"], "expected_answer": answers[case["question"]]}
        for case in cases
    ]


@dataclass(frozen=True)
class Source:
    case_id: str
    script_set: str | None = None


def default_sources() -> dict[str, Source]:
    return {case["question"]: Source(case["case_id"]) for case in shop_cases()}


def exported_sources() -> dict[str, Source]:
    return {
        case["question"]: Source(case["case_id"], name)
        for name, folder in EXPORTED_SETS.items()
        for case in json.loads((folder / "cases.json").read_text(encoding="utf-8"))
    }


def export_cases(python: str | Path, path: Path) -> Path:
    done = subprocess.run(
        [str(python), "-m", "shop_agent.platform_cases", "--output", str(path)], cwd=SHOP_AGENT,
        env=child_environment(PYTHONDONTWRITEBYTECODE="1"), capture_output=True, text=True, timeout=120,
    )
    if done.returncode:
        raise FullRunError(f"The exporter ended with exit code {done.returncode}: {done.stderr.strip()[-300:]}")
    return path


def _changed(source: Path, path: Path, change: Callable[[dict[str, Any]], None]) -> Path:
    document = json.loads(source.read_text(encoding="utf-8"))
    for case in document["cases"]:
        change(case)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def _exported_answers() -> dict[str, str]:
    return {question: text for folder in EXPORTED_SETS.values() for question, text in scripted_answers(folder).items()}


def with_scripted_answers(source: Path, path: Path) -> Path:
    answers = _exported_answers()
    return _changed(source, path, lambda case: case.update(expected_answer=answers[case["question"]]))


def cases_without_answer_text(path: Path) -> list[str]:
    return [
        case["external_case_id"] for case in json.loads(path.read_text(encoding="utf-8"))["cases"]
        if "answer_text" not in case["metadata"]["evaluation_criteria"]
    ]


def with_every_answer_text(source: Path, path: Path) -> Path:
    answers = _exported_answers()
    return _changed(source, path, lambda case: case["metadata"]["evaluation_criteria"].setdefault(
        "answer_text", {"must_mention": [answers[case["question"]]]}
    ))


def without_one_answer_text(source: Path, path: Path) -> Path:
    first = json.loads(source.read_text(encoding="utf-8"))["cases"][0]["external_case_id"]

    def change(case: dict[str, Any]) -> None:
        if case["external_case_id"] == first:
            case["metadata"]["evaluation_criteria"].pop("answer_text", None)

    return _changed(source, path, change)


def keep_cases(source: Path, path: Path, chosen: list[str]) -> Path:
    document = json.loads(source.read_text(encoding="utf-8"))
    known = [case["external_case_id"] for case in document["cases"]]
    if len(set(chosen)) != len(chosen):
        raise FullRunError("A case id is given twice.")
    unknown = [name for name in chosen if name not in known]
    if unknown:
        raise FullRunError(f"Unknown cases: {', '.join(unknown)}. Known cases: {', '.join(known)}.")
    document["cases"] = [case for case in document["cases"] if case["external_case_id"] in chosen]
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return path


def add_tenant(session: Session) -> str:
    owner = User(display_name="Full run owner")
    session.add(owner)
    session.flush()
    tenant = TenancyService(session).create_tenant(slug="full-run", name="Full run", owner_user_id=owner.user_id)
    return str(tenant.tenant_id)


def add_dataset(session: Session, tenant_id: str, cases: list[dict[str, str]]) -> None:
    session.add(Dataset(dataset_id="shop-default", name="Shop default cases", tenant_id=tenant_id))
    session.flush()
    session.add(
        DatasetVersion(
            dataset_version_id=DATASET_VERSION_ID, dataset_id="shop-default", version="1",
            case_count=len(cases), tenant_id=tenant_id,
            metadata_json={
                "data_class": "SYNTHETIC",
                "is_active": True,
                "quality_status": "validated",
                "validation_evidence_refs": ["examples/shop_agent/cases.json"],
                "requirement_types_covered": ["answer_correctness"],
                "metrics_covered": ["exact_match"],
            },
        )
    )
    session.flush()
    for case in cases:
        session.add(
            EvaluationCase(
                case_id=case["case_id"], external_case_id=case["case_id"], question=case["question"],
                expected_answer=case["expected_answer"], dataset_version_id=DATASET_VERSION_ID, tenant_id=tenant_id,
            )
        )
    session.flush()
    finalize_dataset_version(session, DATASET_VERSION_ID)


def shop_profile(number: str, write_handling: str | None) -> AgentProfile:
    return AgentProfile(
        profile_version=number, adapter_version="shop-agent-http-1", visibility_level="V3",
        capabilities={"tools": "YES", "retrieval": "NO", "planning": "NO", "memory": "NO",
                      "multi_turn": "NO", "multi_agent": "NO"},
        tools=TOOLS, limits={"max_steps": 8}, write_handling=write_handling,
    )


def add_profile(session: Session, version_id: str, *, number: str = "1", write_handling: str | None) -> None:
    AgentProfileRepository(session).create(version_id, shop_profile(number, write_handling))


class Api:
    def __init__(self, port: int, key: str, tenant_id: str) -> None:
        self._base = f"http://127.0.0.1:{port}"
        self._key = key
        self._tenant_id = tenant_id

    def call(self, method: str, path: str, document: dict[str, Any] | None = None) -> tuple[int, Any]:
        request = urllib.request.Request(
            self._base + path, method=method,
            data=None if document is None else json.dumps(document).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._key}",
                     "X-Tenant-ID": self._tenant_id},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def alive(self) -> bool:
        try:
            return self.call("GET", "/health/live")[0] == 200
        except OSError:
            return False

    def register(self, number: str, parent: str | None, requested_metrics: tuple[str, ...] = (), **fields: Any) -> str:
        source = hashlib.sha256(f"shop agent registration {number}".encode()).hexdigest()
        status, answer = self.call("POST", "/api/v1/agents/versions", {
            "agent_id": AGENT_ID, "version": number, "agent_type": "agentic_rag", "code_hash": source,
            "prompt_version": "shop-prompt-1", "model_provider": "shop-agent", "model_name": "scripted-shop-model",
            "config": {"policy": "shop-rules-1"}, "artifacts": {"tool_schema": "sha256:shop-tools-1"},
            **({} if parent is None else {"parent_version_id": parent}),
            **({"requested_metrics": list(requested_metrics)} if requested_metrics else {}),
            **fields,
        })
        if status != 201:
            raise FullRunError(f"The registration answered {status}: {answer}")
        return answer["agent_version_id"]


class Stack:
    def __init__(self, name: str, server: Postgres, output: Path, agent_python: Path) -> None:
        self.name = name
        self.output = output / name
        self.processes = Processes(self.output)
        self.runs_root = self.output / "shop-runs"
        self._agent_python = agent_python
        self._url = server.url(name)
        self.engine: Engine = create_engine(self._url, pool_pre_ping=True)
        self._key = secrets.token_hex(24)

    def close(self) -> None:
        self.processes.close()
        self.engine.dispose()

    @contextmanager
    def session(self) -> Iterator[Session]:
        with Session(self.engine, expire_on_commit=False) as session, session.begin():
            yield session

    def runs_of(self, script_set: str | None) -> Path:
        return self.runs_root if script_set is None else self.runs_root / script_set

    def command(self, module: str, *arguments: str) -> str:
        done = subprocess.run(
            [sys.executable, "-m", f"ai_eval_platform.entrypoints.{module}", *arguments], cwd=self.output,
            env=child_environment(DATABASE_URL=self._url), capture_output=True, text=True, timeout=120,
        )
        if done.returncode:
            raise FullRunError(f"{module} ended with exit code {done.returncode}: {done.stderr.strip()[-300:]}")
        return done.stdout.strip()

    def start_agent(self, script_set: str | None = None) -> tuple[subprocess.Popen[bytes], str]:
        process = self.processes.start(
            "agent" if script_set is None else f"agent-{script_set}",
            [str(self._agent_python), "-u", "-m", "shop_agent.server", "--port", "0",
             "--runs-root", str(self.runs_of(script_set)),
             *(() if script_set is None else ("--scripts", script_set))],
            cwd=SHOP_AGENT, env=child_environment(PYTHONDONTWRITEBYTECODE="1"), pipe=True,
        )
        lines: queue.Queue[bytes] = queue.Queue()

        def read_until_exit() -> None:
            for line in process.stdout:
                lines.put(line)
            lines.put(b"")

        threading.Thread(target=read_until_exit, daemon=True).start()
        try:
            url = wait_for_address(lines, START_SECONDS)
        except queue.Empty:
            url = None
        if url is None:
            raise FullRunError("The shop agent did not report its address; see agent.log.")
        return process, url

    def start_api(self, agent_url: str, tenant_id: str, **settings: str) -> Api:
        port = free_port()
        process = self.processes.start(
            "api", [sys.executable, "-m", "ai_eval_platform.entrypoints.api"], cwd=self.output,
            env=child_environment(
                DATABASE_URL=self._url, API_HOST="127.0.0.1", API_PORT=str(port), EVAL_API_KEY=self._key,
                EVAL_API_KEY_TENANT=tenant_id, AI_EVAL_AGENT_URL=agent_url, **settings,
            ),
        )
        api = Api(port, self._key, tenant_id)
        wait_for("The API", lambda: api.alive() or process.poll() is not None)
        if process.poll() is not None:
            raise FullRunError(f"The API ended with exit code {process.returncode}; see api.log.")
        return api

    def start_worker(self, agent_url: str, name: str = "worker", **settings: str) -> subprocess.Popen[bytes]:
        return self.processes.start(
            name, [sys.executable, "-m", "ai_eval_platform.entrypoints.evaluation_worker"], cwd=self.output,
            env=child_environment(
                DATABASE_URL=self._url, AI_EVAL_AGENT_URL=agent_url, AI_EVAL_WORKER_POLL_SECONDS="0.2", **settings
            ),
        )
