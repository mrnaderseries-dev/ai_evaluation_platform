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

from .agent import (
    DEFAULT_INSTRUCTIONS,
    INSTRUCTION_VERSIONS,
    instructions_identity,
    run_agent,
)
from .events import MAX_RUN_ID_LENGTH, EventRecorder
from .models import (
    ModelFactory,
    ProviderError,
    RequestLimitReachedError,
    UnscriptedQuestionError,
    load_scripts,
    scripted_model_factory,
)
from .provider import (
    KEY_VARIABLE,
    ProviderConfigurationError,
    ProviderSettings,
    provider_model_factory,
)
from .runs import RunStore
from .script_sets import DEFAULT_SET, SCRIPT_SETS
from .shop import Shop

HOST = "127.0.0.1"
PATH = "/invoke"
INSTRUCTIONS_PATH = "/instructions"
SCHEMA_VERSION = "1.1"
MAX_BODY_BYTES = 1_000_000
SCRIPTED = "scripted"
OPENAI_COMPATIBLE = "openai-compatible"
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
    def __init__(
        self, runs_root: Path, model_factory: ModelFactory, instructions: str
    ) -> None:
        self._runs = RunStore(runs_root)
        self._model_factory = model_factory
        self.instructions = instructions

    def invoke(self, request: RunRequest) -> dict[str, Any]:
        attempt = self._runs.start(request.run_id)
        recorder = EventRecorder(request.run_id, request.started_event_id)
        result = run_agent(
            question=request.question,
            shop=Shop(attempt.database),
            source=self._model_factory(),
            recorder=recorder,
            instructions=self.instructions,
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

    def do_GET(self) -> None:
        if self.path != INSTRUCTIONS_PATH:
            self._reply(404, {"error": "NOT_FOUND"})
            return

        self._reply(200, instructions_identity(self.server.service.instructions))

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
        except RequestLimitReachedError as error:
            print(f"request limit reached: {error}", file=sys.stderr, flush=True)
            self._reply(403, {"error": "REQUEST_LIMIT_REACHED", "message": str(error)})
        except ProviderError as error:
            detail = f" {error.detail}" if error.detail else ""
            print(f"provider error: {error}{detail}", file=sys.stderr, flush=True)
            status, code = (
                (503, "PROVIDER_UNAVAILABLE")
                if error.repeatable
                else (424, "PROVIDER_REJECTED")
            )
            self._reply(status, {"error": code, "message": str(error)})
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
        host: str = HOST,
        runs_root: Path = DEFAULT_RUNS_ROOT,
        model_factory: ModelFactory | None = None,
        instructions: str = DEFAULT_INSTRUCTIONS,
    ) -> None:
        self.service = AgentService(
            runs_root, model_factory or scripted_model_factory(), instructions
        )
        super().__init__((host, port), _Handler)

    @property
    def url(self) -> str:
        return f"http://{self.server_address[0]}:{self.server_address[1]}{PATH}"


def _model_factory(
    parser: argparse.ArgumentParser, arguments: argparse.Namespace
) -> ModelFactory:
    provider = {
        "--base-url": arguments.base_url,
        "--model-id": arguments.model_id,
        "--max-requests": arguments.max_requests,
    }

    if arguments.model == SCRIPTED:
        given = [name for name, value in provider.items() if value is not None]

        if given:
            parser.error(f"{', '.join(given)} needs --model {OPENAI_COMPATIBLE}")

        scripts = SCRIPT_SETS[arguments.scripts or DEFAULT_SET].scripts
        return scripted_model_factory(load_scripts(scripts))

    if arguments.scripts is not None:
        parser.error(f"--scripts needs --model {SCRIPTED}")

    missing = [name for name, value in provider.items() if value is None]

    if missing:
        parser.error(f"--model {OPENAI_COMPATIBLE} needs {', '.join(missing)}")

    try:
        return provider_model_factory(
            ProviderSettings(
                base_url=arguments.base_url,
                model_id=arguments.model_id,
                max_requests=arguments.max_requests,
            ),
            os.environ.get(KEY_VARIABLE),
        )
    except ProviderConfigurationError as error:
        parser.error(str(error))


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.server")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    parser.add_argument("--scripts", choices=SCRIPT_SETS)
    parser.add_argument(
        "--model", choices=(SCRIPTED, OPENAI_COMPATIBLE), default=SCRIPTED
    )
    parser.add_argument(
        "--instructions", choices=INSTRUCTION_VERSIONS, default=DEFAULT_INSTRUCTIONS
    )
    parser.add_argument("--base-url")
    parser.add_argument("--model-id")
    parser.add_argument("--max-requests", type=int)
    arguments = parser.parse_args()
    model_factory = _model_factory(parser, arguments)

    with AgentServer(
        host=arguments.host,
        port=arguments.port,
        runs_root=arguments.runs_root,
        model_factory=model_factory,
        instructions=arguments.instructions,
    ) as server:
        identity = instructions_identity(arguments.instructions)
        print(f"instructions {identity['version']} sha256={identity['sha256']}")
        print(f"shop agent listening on {server.url}", flush=True)

        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
