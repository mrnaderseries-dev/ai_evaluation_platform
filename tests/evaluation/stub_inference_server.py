"""A real HTTP server that speaks the OpenAI inference wire format.

The engine adapters are only worth anything if they work against an actual
socket: a fake object proves the code path, not the protocol. This server runs
on a loopback port in a background thread, so the tests exercise JSON encoding,
HTTP status handling, response parsing and error mapping for real — with no
network access, no credentials and no cost.

It is a *stub model*, not a stub transport: the judge reading its reply, and the
embedder's vectors, are produced by this server exactly as a llama.cpp, Ollama
or hosted endpoint would produce them. The tests assert the platform's handling
of that data, never the quality of a model.
"""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _embed(text: str, *, dimension: int) -> list[float]:
    """A deterministic bag-of-hashed-tokens vector.

    Only the ordering property matters for the tests: texts that share tokens
    are more similar than texts that share none. It makes no claim to be a
    semantic embedding, and nothing here is ever used as a production model.
    """
    vector = [0.0] * dimension

    for token in text.lower().split():
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dimension
        vector[index] += 1.0

    if not any(vector):  # keep the vector non-zero so cosine is defined
        vector[0] = 1.0

    return vector


class StubInferenceServer:
    """A loopback inference endpoint with knobs for every failure mode."""

    def __init__(
        self,
        *,
        chat_reply: str = "1.0",
        chat_status: int = 200,
        chat_body: str | None = None,
        embedding_dimension: int = 16,
        embedding_status: int = 200,
        embedding_body: str | None = None,
        embedding_indexes: tuple[int, ...] | None = None,
        echo_prompt: bool = False,
    ) -> None:
        self.chat_reply = chat_reply
        self.chat_status = chat_status
        self.chat_body = chat_body
        self.embedding_dimension = embedding_dimension
        self.embedding_status = embedding_status
        self.embedding_body = embedding_body
        self.embedding_indexes = embedding_indexes
        self.echo_prompt = echo_prompt

        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.authorizations: list[str | None] = []

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )

    # -- lifecycle -------------------------------------------------------

    def start(self) -> "StubInferenceServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> "StubInferenceServer":
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # -- addressing ------------------------------------------------------

    @property
    def base_url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    # -- helpers ---------------------------------------------------------

    def payloads_for(self, path: str) -> list[dict[str, Any]]:
        return [
            payload
            for request_path, payload in self.requests
            if request_path.endswith(path)
        ]

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None:  # silence the console
                return

            def _send(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802 - http.server's API
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"

                try:
                    payload = json.loads(raw)
                except ValueError:
                    payload = {"__unparsed__": raw.decode("utf-8", "replace")}

                stub.requests.append((self.path, payload))
                stub.authorizations.append(self.headers.get("Authorization"))

                if self.path.endswith("/chat/completions"):
                    if stub.chat_body is not None:
                        return self._send(
                            stub.chat_status, stub.chat_body.encode("utf-8")
                        )
                    return self._send(
                        stub.chat_status, json.dumps(stub._chat_payload()).encode()
                    )

                if self.path.endswith("/embeddings"):
                    if stub.embedding_body is not None:
                        return self._send(
                            stub.embedding_status,
                            stub.embedding_body.encode("utf-8"),
                        )
                    return self._send(
                        stub.embedding_status,
                        json.dumps(stub._embedding_payload(payload)).encode(),
                    )

                return self._send(404, b'{"error": "unknown path"}')

        return Handler

    def _chat_payload(self) -> dict[str, Any]:
        reply = self.chat_reply

        if self.echo_prompt and self.requests:
            prompt = str(
                (self.requests[-1][1].get("messages") or [{}])[0].get(
                    "content", ""
                )
            )
            reply = f"PROMPT_SEEN::{prompt[:40]}"

        return {
            "id": "stub-completion",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": reply},
                    "finish_reason": "stop",
                }
            ],
        }

    def _embedding_payload(self, request: dict[str, Any]) -> dict[str, Any]:
        inputs = request.get("input")

        if isinstance(inputs, str):
            inputs = [inputs]

        if not isinstance(inputs, list):
            inputs = []

        entries = [
            {
                "object": "embedding",
                "index": index,
                "embedding": _embed(str(text), dimension=self.embedding_dimension),
            }
            for index, text in enumerate(inputs)
        ]

        if self.embedding_indexes is not None:
            # Re-label the indexes so the client has to sort by them.
            for entry, index in zip(entries, self.embedding_indexes):
                entry["index"] = index

        return {
            "object": "list",
            "data": entries,
            "model": request.get("model", "stub"),
        }
