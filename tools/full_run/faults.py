from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit, urlunsplit

FORWARD_TIMEOUT_SECONDS = 60
Fault = Callable[[int, dict[str, Any], dict[str, Any]], dict[str, Any]]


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
                with proxy._lock:
                    proxy.requests += 1
                    number = proxy.requests
                status, answer = proxy._forward(body)
                if status == 200:
                    changed = proxy._fault(number, json.loads(body), json.loads(answer))
                    answer = json.dumps(changed).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(answer)))
                    self.end_headers()
                    self.wfile.write(answer)
                except OSError:
                    self.close_connection = True

        return Handler


__all__ = ["FaultProxy", "HoldOnce", "broken_second_event", "slow_for", "unchanged", "without_second_event"]
