from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "sk-fake-3f9d1c7e5b2a4860"
REQUESTED = "requested-model"
RETURNED = "returned-model-2026-12-01"
USAGE = {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52}


def tool(name, arguments, call_id="provider-call"):
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": text},
    }


def message(*tool_calls, content=None, model=RETURNED, usage=USAGE):
    document = {
        "id": "completion-1",
        "object": "chat.completion",
        "created": 1,
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls" if tool_calls else "stop",
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": list(tool_calls) or None,
                },
            }
        ],
    }

    if model is not None:
        document["model"] = model

    if usage is not None:
        document["usage"] = usage

    return 200, {}, document


def final(text="done", **options):
    return message(tool("final_answer", {"answer": text}), **options)


def lookup(order_id="ORD-1001", **options):
    return message(tool("find_order", {"order_id": order_id}), **options)


def failure(status, headers=None, text="refused"):
    return status, headers or {}, {"error": {"message": text}}


class FakeProvider:
    def __init__(self, replies):
        self._replies = replies
        self._lock = threading.Lock()
        self.requests = []
        self.base_url = ""

    def reply(self, path, headers, body):
        with self._lock:
            self.requests.append((path, headers, body))
            number = len(self.requests)

        if callable(self._replies):
            return self._replies(number)

        return self._replies[number - 1]


@contextmanager
def fake_provider(replies):
    provider = FakeProvider(replies)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            reply = provider.reply(
                self.path, {k.lower(): v for k, v in self.headers.items()}, body
            )

            if isinstance(reply, float):
                time.sleep(reply)
                self.close_connection = True
                return

            status, headers, document = reply
            data = (
                document if isinstance(document, bytes) else json.dumps(document).encode()
            )
            self.send_response(status)

            for name, value in headers.items():
                self.send_header(name, value)

            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format, *args):
            return None

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = True
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        provider.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"

        try:
            yield provider
        finally:
            server.shutdown()
            thread.join(timeout=10)
