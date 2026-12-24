"""Transport details the pilot runner needs: 429 status, Retry-After, finish_reason, User-Agent."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ai_eval_platform.evaluation.engines import openai_compatible
from ai_eval_platform.evaluation.engines.groundedness_judge import GroundednessJudge
from ai_eval_platform.evaluation.engines.openai_compatible import OpenAICompatibleChatModel
from ai_eval_platform.evaluation.engines.protocols import EngineTransportError
from ai_eval_platform.evaluation.failures import MeasurementFailureKind


class ScriptedServer:
    def __init__(self, responses):
        self.responses = list(responses)
        self.user_agents = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return None

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stub.user_agents.append(self.headers.get("User-Agent"))
                status, headers, body = stub.responses.pop(0)
                data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc_info):
        self._server.shutdown()
        self._server.server_close()

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"


def completion(content="1.0", finish_reason="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}]}


def test_a_429_is_a_transport_error_with_status_and_retry_after():
    with ScriptedServer([(429, {"Retry-After": "7"}, {"error": "rate limited"})]) as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")
        with pytest.raises(EngineTransportError) as caught:
            model.generate("x")

    assert caught.value.status_code == 429
    assert caught.value.retry_after == "7"
    assert caught.value.failure_kind is MeasurementFailureKind.PROVIDER_ERROR


def test_an_http_error_without_retry_after_has_none():
    with ScriptedServer([(503, {}, "loading")]) as server:
        with pytest.raises(EngineTransportError) as caught:
            OpenAICompatibleChatModel(base_url=server.base_url, model="m").generate("x")

    assert caught.value.status_code == 503
    assert caught.value.retry_after is None


def test_a_transport_error_without_http_status_has_no_status():
    model = OpenAICompatibleChatModel(base_url="http://127.0.0.1:1/v1", model="m", timeout=2.0)
    with pytest.raises(EngineTransportError) as caught:
        model.generate("x")
    assert getattr(caught.value, "status_code", None) is None


@pytest.mark.parametrize(("finish_reason", "expected"), [("length", "length"), ("stop", "stop"), (None, None), (3, None)])
def test_the_finish_reason_of_the_last_reply_is_kept(finish_reason, expected):
    with ScriptedServer([(200, {}, completion(finish_reason=finish_reason))]) as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")
        assert model.last_finish_reason is None
        assert model.generate("x") == "1.0"
    assert model.last_finish_reason == expected


def test_the_finish_reason_is_reset_when_a_later_call_fails():
    with ScriptedServer([(200, {}, completion(finish_reason="length")), (500, {}, "boom")]) as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")
        model.generate("x")
        with pytest.raises(EngineTransportError):
            model.generate("x")
    assert model.last_finish_reason is None


def test_the_finish_reason_is_kept_when_the_content_is_empty():
    with ScriptedServer([(200, {}, completion(content="", finish_reason="length"))]) as server:
        model = OpenAICompatibleChatModel(base_url=server.base_url, model="m")
        with pytest.raises(Exception):
            model.generate("x")
    assert model.last_finish_reason == "length"


def test_a_fixed_product_user_agent_is_sent():
    with ScriptedServer([(200, {}, completion())]) as server:
        OpenAICompatibleChatModel(base_url=server.base_url, model="m").generate("x")
    assert server.user_agents == [openai_compatible.USER_AGENT]
    assert openai_compatible.USER_AGENT.startswith("ai-eval-platform")
    assert "Python-urllib" not in openai_compatible.USER_AGENT


def test_the_groundedness_identity_is_unchanged_by_the_transport_additions():
    model = OpenAICompatibleChatModel(base_url="http://judge.example:8080/v1", model="judge-model")
    assert GroundednessJudge(model).manifest.manifest_hash == "a0bd1f80689a7d948a91b7c35a90309f8da1c8cecf9e89769cd7b011a05665e8"
