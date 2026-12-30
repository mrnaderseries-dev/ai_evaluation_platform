from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit, urlunsplit

FORWARD_TIMEOUT_SECONDS = 60
UNAVAILABLE_CAUSES = frozenset({"UNAVAILABLE", "TIMEOUT", "RATE_LIMITED"})


@dataclass(frozen=True)
class FaultReply:
    status: int
    body: bytes
    content_type: str = "application/json"
    declared_length: int | None = None
    close_connection: bool = False


Fault = Callable[[int, dict[str, Any], dict[str, Any]], "dict[str, Any] | FaultReply"]


def unchanged(_number: int, _request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
    return answer


def slow_for(question: str, seconds: float) -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        if request["question"] == question:
            time.sleep(seconds)
        return answer

    return fault


def without_second_event(question: str) -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        if request["question"] != question:
            return answer
        return {**answer, "events": [item for item in answer["events"] if item["sequence_number"] != 2]}

    return fault


def broken_second_event(question: str) -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        if request["question"] != question:
            return answer
        return {
            **answer,
            "events": [
                {**item, "payload": {}} if item["sequence_number"] == 2 else item for item in answer["events"]
            ],
        }

    return fault


def unauthorized_for(question: str) -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        if request["question"] != question:
            return answer
        return FaultReply(401, b'{"detail": "unauthorized"}')

    return fault


def server_error_once(question: str) -> Fault:
    lock = threading.Lock()
    failed = False

    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        nonlocal failed
        if request["question"] != question:
            return answer
        with lock:
            if failed:
                return answer
            failed = True
        return FaultReply(500, b'{"detail": "server error"}')

    return fault


def connection_closes_mid_answer(question: str) -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        if request["question"] != question:
            return answer
        whole = json.dumps(answer).encode("utf-8")
        return FaultReply(
            200,
            whole[: max(1, len(whole) // 2)],
            declared_length=len(whole),
            close_connection=True,
        )

    return fault


def not_json_body(question: str) -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        if request["question"] != question:
            return answer
        return FaultReply(200, b"this answer is not json", content_type="text/plain")

    return fault


def step_limit_then_answer(question: str) -> Fault:
    lock = threading.Lock()
    limited = False

    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        nonlocal limited
        if request["question"] != question:
            return answer
        with lock:
            if limited:
                return answer
            limited = True
        return {**answer, "stop_reason": "STEP_LIMIT"}

    return fault


def _supports_model_unavailable(event: Any) -> bool:
    if not isinstance(event, Mapping) or event.get("event_type") != "error":
        return False
    payload = event.get("payload")
    return (
        isinstance(payload, Mapping)
        and payload.get("component") == "model"
        and payload.get("error_type") in UNAVAILABLE_CAUSES
    )


def claimed_stop_without_support(question: str, code: str = "MODEL_UNAVAILABLE") -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        if request["question"] != question:
            return answer
        document = {key: value for key, value in answer.items() if key != "stop_reason"}
        events = document.get("events")
        if isinstance(events, list):
            document["events"] = [item for item in events if not _supports_model_unavailable(item)]
        document["claimed_stop_code"] = code
        return document

    return fault


def unknown_claimed_stop_code(question: str, code: str = "OUT_OF_COFFEE") -> Fault:
    def fault(_number: int, request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any] | FaultReply:
        if request["question"] != question:
            return answer
        document = {key: value for key, value in answer.items() if key != "stop_reason"}
        document["claimed_stop_code"] = code
        return document

    return fault


class HoldOnce:
    def __init__(self, number: int) -> None:
        self._number = number
        self.reached = threading.Event()
        self.release = threading.Event()

    def __call__(self, number: int, _request: dict[str, Any], answer: dict[str, Any]) -> dict[str, Any]:
        if number == self._number:
            self.reached.set()
            self.release.wait(FORWARD_TIMEOUT_SECONDS)
        return answer


class FaultProxy:
    def __init__(self, target: str | Mapping[str, str], fault: Fault = unchanged) -> None:
        self._target = target
        self._fault = fault
        self._lock = threading.Lock()
        self.requests = 0
        self._questions: dict[str, int] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FaultProxy:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/invoke"

    def requests_for(self, question: str) -> int:
        with self._lock:
            return self._questions.get(question, 0)

    def _forward(self, body: bytes) -> tuple[int, bytes]:
        target = self._target if isinstance(self._target, str) else self._target[json.loads(body)["question"]]
        request = urllib.request.Request(
            target, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=FORWARD_TIMEOUT_SECONDS) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def _forward_get(self, path: str) -> tuple[int, bytes]:
        base = self._target if isinstance(self._target, str) else next(iter(self._target.values()))
        parts = urlsplit(base)
        address = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        request = urllib.request.Request(address, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=FORWARD_TIMEOUT_SECONDS) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return None

            def do_GET(self) -> None:
                status, answer = proxy._forward_get(self.path)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(answer)))
                    self.end_headers()
                    self.wfile.write(answer)
                except OSError:
                    self.close_connection = True

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                request = json.loads(body)
                with proxy._lock:
                    proxy.requests += 1
                    number = proxy.requests
                    question = request["question"]
                    proxy._questions[question] = proxy._questions.get(question, 0) + 1
                status, answer = proxy._forward(body)
                if status == 200:
                    changed = proxy._fault(number, request, json.loads(answer))
                    reply = changed if isinstance(changed, FaultReply) else FaultReply(
                        200, json.dumps(changed).encode("utf-8")
                    )
                else:
                    reply = FaultReply(status, answer)
                try:
                    self.send_response(reply.status)
                    self.send_header("Content-Type", reply.content_type)
                    self.send_header(
                        "Content-Length",
                        str(reply.declared_length if reply.declared_length is not None else len(reply.body)),
                    )
                    if reply.close_connection:
                        self.send_header("Connection", "close")
                        self.close_connection = True
                    self.end_headers()
                    self.wfile.write(reply.body)
                    self.wfile.flush()
                    if reply.close_connection:
                        self.close_connection = True
                except OSError:
                    self.close_connection = True

        return Handler


__all__ = [
    "FaultProxy",
    "FaultReply",
    "HoldOnce",
    "broken_second_event",
    "claimed_stop_without_support",
    "connection_closes_mid_answer",
    "not_json_body",
    "server_error_once",
    "slow_for",
    "step_limit_then_answer",
    "unauthorized_for",
    "unchanged",
    "unknown_claimed_stop_code",
    "without_second_event",
]
