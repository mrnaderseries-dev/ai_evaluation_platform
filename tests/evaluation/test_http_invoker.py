"""The HTTP agent transport: one real POST, parsed, or a real failure.

Every test drives a real socket against a scripted local HTTP server, so the
bearer header, the JSON body, the retry budget and the status handling are
exercised rather than mocked.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from ai_eval_platform.evaluation.engines.http_invoker import (
    HttpAgentInvoker,
    http_invoker_from_environment,
)
from ai_eval_platform.evaluation.errors import (
    EvaluationConfigurationError,
    EvaluationExecutionError,
)
from ai_eval_platform.entrypoints.composition import (
    RuntimeConfigurationError,
    build_http_agent_invoker,
)
from tests.evaluation.repeat_support import RuleListener

CONTEXT = {
    "agent_id": "agent-1",
    "agent_version_id": "ver-2",
    "agent_version": "2.0.0",
}


class Script:
    """Scripted responses plus a record of every request the server saw."""

    def __init__(self) -> None:
        self.responses: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []

    def add(
        self,
        *,
        status: int = 200,
        body: Any = None,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
        delay: float = 0.0,
    ) -> None:
        if raw is not None:
            payload = raw
        else:
            payload = json.dumps(body if body is not None else {}).encode()

        self.responses.append(
            {
                "status": status,
                "body": payload,
                "headers": headers or {},
                "delay": delay,
            }
        )


class Handler(BaseHTTPRequestHandler):
    script: Script

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        self.script.requests.append(
            {
                "path": self.path,
                "headers": {key: value for key, value in self.headers.items()},
                "body": json.loads(raw or b"{}"),
            }
        )

        if self.script.responses:
            response = self.script.responses.pop(0)
        else:
            response = {
                "status": 500,
                "body": b"no scripted response",
                "headers": {},
                "delay": 0.0,
            }

        if response["delay"]:
            time.sleep(response["delay"])

        self.send_response(response["status"])

        for name, value in response["headers"].items():
            self.send_header(name, value)

        self.send_header("Content-Length", str(len(response["body"])))
        self.end_headers()

        try:
            self.wfile.write(response["body"])
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture()
def agent_server():
    script = Script()
    handler = type("ScriptedHandler", (Handler,), {"script": script})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        yield script, f"http://127.0.0.1:{httpd.server_address[1]}/evaluate"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def invoker(url: str, **kwargs: Any) -> HttpAgentInvoker:
    kwargs.setdefault("sleep", lambda seconds: None)
    return HttpAgentInvoker(url=url, **kwargs)


def ask(target: HttpAgentInvoker):
    return target.invoke(
        agent_id=CONTEXT["agent_id"],
        agent_version_id=CONTEXT["agent_version_id"],
        agent_version=CONTEXT["agent_version"],
        question="What is 2 + 2?",
        repeats=RuleListener(),
    )


def test_posts_question_with_context_and_bearer_token(agent_server):
    script, url = agent_server
    script.add(body={"content": "4"})

    answer = ask(invoker(url, token="s3cret-token"))

    assert answer.content == "4"
    assert isinstance(answer.latency_ms, int) and answer.latency_ms >= 0
    assert answer.tool_calls == ()

    request = script.requests[0]
    assert request["path"] == "/evaluate"
    assert request["headers"]["Content-Type"] == "application/json"
    assert request["headers"]["Authorization"] == "Bearer s3cret-token"
    assert request["body"] == {
        "question": "What is 2 + 2?",
        "context": CONTEXT,
    }


def test_no_authorization_header_without_a_token(agent_server):
    script, url = agent_server
    script.add(body={"content": "4"})

    ask(invoker(url))

    assert "Authorization" not in script.requests[0]["headers"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"content": "from content"}, "from content"),
        ({"answer": "from answer"}, "from answer"),
        ({"text": "from text"}, "from text"),
        ({"choices": [{"message": {"content": "from choices"}}]}, "from choices"),
    ],
)
def test_reads_content_from_every_supported_shape(agent_server, body, expected):
    script, url = agent_server
    script.add(body=body)

    assert ask(invoker(url)).content == expected


def test_reads_tool_call_names_in_both_shapes(agent_server):
    script, url = agent_server
    script.add(
        body={
            "content": "",
            "tool_calls": [
                {
                    "name": "search",
                    "arguments": {"q": "weather"},
                    "result": "sunny",
                    "latency_ms": 7,
                },
                {
                    "function": {
                        "name": "calculator",
                        "arguments": '{"expression": "2 + 2"}',
                    }
                },
            ],
        }
    )

    answer = ask(invoker(url))

    assert [call.name for call in answer.tool_calls] == ["search", "calculator"]
    assert answer.tool_calls[0].arguments == {"q": "weather"}
    assert answer.tool_calls[0].result == "sunny"
    assert answer.tool_calls[0].latency_ms == 7
    assert answer.tool_calls[1].arguments == {"expression": "2 + 2"}
    assert answer.tool_calls[1].latency_ms is None


def test_preserves_citations_and_the_retrieved_context(agent_server):
    script, url = agent_server
    script.add(
        body={
            "content": "4",
            "citations": ["doc-1"],
            "context_resources": ["doc-1", "doc-2"],
            "context_contents": [
                "The answer to the question is 4.",
                "The answer to the question is 6.",
            ],
        }
    )

    answer = ask(invoker(url))

    assert answer.citations == ("doc-1",)
    assert answer.context_resources == ("doc-1", "doc-2")
    assert answer.context_contents == (
        "The answer to the question is 4.",
        "The answer to the question is 6.",
    )


def test_rejects_a_context_field_that_is_not_a_list_of_strings(agent_server):
    script, url = agent_server
    script.add(body={"content": "4", "context_resources": "doc-1"})

    with pytest.raises(EvaluationExecutionError):
        ask(invoker(url))


def test_retries_a_503_then_returns_the_answer(agent_server):
    script, url = agent_server
    script.add(status=503, body={"error": "starting"})
    script.add(body={"content": "4"})
    waits: list[float] = []

    answer = ask(invoker(url, max_attempts=2, sleep=waits.append))

    assert answer.content == "4"
    assert len(script.requests) == 2
    assert len(waits) == 1


def test_honours_retry_after_up_to_the_ceiling(agent_server):
    script, url = agent_server
    script.add(status=429, headers={"Retry-After": "600"}, body={"error": "slow"})
    script.add(body={"content": "4"})
    waits: list[float] = []

    ask(invoker(url, max_attempts=2, sleep=waits.append))

    assert waits == [8.0]


def test_raises_after_the_retry_budget_is_spent(agent_server):
    script, url = agent_server
    script.add(status=500, body={"error": "one"})
    script.add(status=500, body={"error": "two"})

    with pytest.raises(EvaluationExecutionError) as excinfo:
        ask(invoker(url, max_attempts=2))

    assert "HTTP 500" in str(excinfo.value)
    assert "attempt 2 of 2" in str(excinfo.value)
    assert len(script.requests) == 2


def test_does_not_retry_a_permanent_client_error(agent_server):
    script, url = agent_server
    script.add(status=400, body={"error": "bad request"})

    with pytest.raises(EvaluationExecutionError) as excinfo:
        ask(invoker(url, max_attempts=3))

    assert "HTTP 400" in str(excinfo.value)
    assert len(script.requests) == 1


def test_raises_on_a_non_json_body(agent_server):
    script, url = agent_server
    script.add(raw=b"<html>not json</html>")

    with pytest.raises(EvaluationExecutionError) as excinfo:
        ask(invoker(url))

    assert "non-JSON body" in str(excinfo.value)


def test_raises_on_a_timeout_without_retrying(agent_server):
    script, url = agent_server
    script.add(body={"content": "4"}, delay=0.6)

    with pytest.raises(EvaluationExecutionError) as excinfo:
        ask(invoker(url, timeout=0.05, max_attempts=3))

    assert "timed out" in str(excinfo.value)
    assert len(script.requests) == 1


def test_raises_when_the_connection_is_refused():
    with pytest.raises(EvaluationExecutionError) as excinfo:
        ask(invoker("http://127.0.0.1:1/evaluate", max_attempts=2))

    assert "unreachable" in str(excinfo.value)


def test_invoker_rejects_an_empty_url():
    with pytest.raises(EvaluationConfigurationError):
        HttpAgentInvoker(url="  ")


def test_invoker_rejects_a_non_http_scheme():
    with pytest.raises(EvaluationConfigurationError):
        HttpAgentInvoker(url="ftp://example.test/evaluate")


def test_environment_without_a_url_configures_nothing():
    assert http_invoker_from_environment({}) is None
    assert http_invoker_from_environment({"AI_EVAL_AGENT_URL": "  "}) is None


def test_environment_builds_the_configured_invoker():
    target = http_invoker_from_environment(
        {
            "AI_EVAL_AGENT_URL": "https://agent.test/evaluate",
            "AI_EVAL_AGENT_TOKEN": "token",
            "AI_EVAL_AGENT_TIMEOUT_SECONDS": "12.5",
            "AI_EVAL_AGENT_MAX_ATTEMPTS": "4",
        }
    )

    assert target is not None
    assert target.endpoint == "https://agent.test/evaluate"
    assert target.max_attempts == 2


@pytest.mark.parametrize(
    "environ",
    [
        {"AI_EVAL_AGENT_URL": "https://agent.test", "AI_EVAL_AGENT_TIMEOUT_SECONDS": "0"},
        {"AI_EVAL_AGENT_URL": "https://agent.test", "AI_EVAL_AGENT_TIMEOUT_SECONDS": "soon"},
        {"AI_EVAL_AGENT_URL": "https://agent.test", "AI_EVAL_AGENT_MAX_ATTEMPTS": "0"},
        {"AI_EVAL_AGENT_URL": "https://agent.test", "AI_EVAL_AGENT_MAX_ATTEMPTS": "many"},
    ],
)
def test_environment_rejects_an_invalid_number(environ):
    with pytest.raises(EvaluationConfigurationError):
        http_invoker_from_environment(environ)


def test_composition_maps_a_bad_setting_to_a_configuration_error():
    with pytest.raises(RuntimeConfigurationError):
        build_http_agent_invoker(
            {
                "AI_EVAL_AGENT_URL": "https://agent.test",
                "AI_EVAL_AGENT_TIMEOUT_SECONDS": "0",
            }
        )


def test_composition_returns_none_when_no_agent_is_configured():
    assert build_http_agent_invoker({}) is None
