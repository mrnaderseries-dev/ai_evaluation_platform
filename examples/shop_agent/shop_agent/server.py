from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .agent import run_agent
from .events import MAX_RUN_ID_LENGTH, EventRecorder
from .models import (
    ModelFactory,
    UnscriptedQuestionError,
    load_scripts,
    scripted_model_factory,
)
from .runs import RunStore
from .script_sets import DEFAULT_SET, SCRIPT_SETS
from .shop import Shop

HOST = "127.0.0.1"
PATH = "/invoke"
SCHEMA_VERSION = "1.1"
MAX_BODY_BYTES = 1_000_000
DEFAULT_RUNS_ROOT = Path(__file__).resolve().parent.parent / "runs"


class InvalidRequestError(Exception):
    pass


@dataclass(frozen=True)
class RunRequest:
    question: str
    run_id: str
    started_event_id: str


def _object(document: dict[str, Any], name: str) -> dict[str, Any]:
    value = document.get(name)

    if not isinstance(value, dict):
        raise InvalidRequestError(f"'{name}' must be an object.")

    return value


def _text(document: dict[str, Any], name: str) -> str:
    value = document.get(name)

    if not isinstance(value, str) or not value.strip():
        raise InvalidRequestError(f"'{name}' must be a non-empty string.")

    return value


def parse_request(body: bytes) -> RunRequest:
    try:
        document = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise InvalidRequestError("The body is not JSON.") from None

    if not isinstance(document, dict):
        raise InvalidRequestError("The body must be a JSON object.")

    context = _object(document, "context")

    for name in ("agent_id", "agent_version_id", "agent_version"):
        _text(context, name)

    run = _object(document, "run")
    run_id = _text(run, "run_id")
    _text(run, "producer_id")

    if _text(run, "schema_version") != SCHEMA_VERSION:
        raise InvalidRequestError(f"'schema_version' must be {SCHEMA_VERSION}.")

    if len(run_id) > MAX_RUN_ID_LENGTH or not run_id.isprintable():
        raise InvalidRequestError(
            f"'run_id' must be at most {MAX_RUN_ID_LENGTH} printable characters."
        )

    return RunRequest(
        question=_text(document, "question"),
        run_id=run_id,
        started_event_id=_text(run, "started_event_id"),
    )


class AgentService:
    def __init__(self, runs_root: Path, model_factory: ModelFactory) -> None:
        self._runs = RunStore(runs_root)
        self._model_factory = model_factory

    def invoke(self, request: RunRequest) -> dict[str, Any]:
        attempt = self._runs.start(request.run_id)
        recorder = EventRecorder(request.run_id, request.started_event_id)
        result = run_agent(
            question=request.question,
            shop=Shop(attempt.database),
            source=self._model_factory(),
            recorder=recorder,
        )
        response: dict[str, Any] = {
            "content": result.content,
            "events": recorder.events(),
        }

        if result.step_limit_reached:
            response["stop_reason"] = "STEP_LIMIT"

        attempt.finish(response)
        return response


class _Handler(BaseHTTPRequestHandler):
    timeout = 30
    server: "AgentServer"

    def do_POST(self) -> None:
        if self.path != PATH:
            self._reply(404, {"error": "NOT_FOUND"})
            return

        try:
            request = parse_request(self._body())
            response = self.server.service.invoke(request)
        except InvalidRequestError as error:
            self._reply(400, {"error": "INVALID_REQUEST", "message": str(error)})
        except UnscriptedQuestionError as error:
            self._reply(422, {"error": "UNSCRIPTED_QUESTION", "message": str(error)})
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._reply(500, {"error": "AGENT_FAILED"})
        else:
            self._reply(200, response)

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise InvalidRequestError("Content-Length is required.") from None

        if not 0 <= length <= MAX_BODY_BYTES:
            raise InvalidRequestError("The body size is not accepted.")

        return self.rfile.read(length)

    def _reply(self, status: int, document: dict[str, Any]) -> None:
        body = json.dumps(document).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return None


class AgentServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def __init__(
        self,
        *,
        port: int,
        runs_root: Path = DEFAULT_RUNS_ROOT,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self.service = AgentService(
            runs_root, model_factory or scripted_model_factory()
        )
        super().__init__((HOST, port), _Handler)

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.server_address[1]}{PATH}"


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.server")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    parser.add_argument("--scripts", choices=SCRIPT_SETS, default=DEFAULT_SET)
    arguments = parser.parse_args()
    scripts = load_scripts(SCRIPT_SETS[arguments.scripts].scripts)

    with AgentServer(
        port=arguments.port,
        runs_root=arguments.runs_root,
        model_factory=scripted_model_factory(scripts),
    ) as server:
        print(f"shop agent listening on {server.url}", flush=True)

        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
