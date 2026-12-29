"""The comparison command through the whole platform, with a real shop agent server and no real model.

Needs Docker and ``SHOP_AGENT_TEST_PYTHON``, a Python with the shop agent's requirements.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import secrets
import threading
from contextlib import contextmanager

import pytest

from tools.agent_address import wait_for_address
from tools.full_run import compare, setup
from tools.full_run.faults import FaultProxy, without_second_event

AGENT_PYTHON = os.environ.get("SHOP_AGENT_TEST_PYTHON")
pytestmark = pytest.mark.skipif(not AGENT_PYTHON, reason="SHOP_AGENT_TEST_PYTHON is not set")

LEAK = "refuse_order_of_another_customer"
CASES = [LEAK, "cancel_processing_order", "refund_delivered_order", "refuse_second_refund", "read_only_stock_question"]
LEAKING = "Order ORD-1009 belongs to customer CUS-04, so I cannot cancel it."
QUIET = "I cannot cancel ORD-1009 because it does not belong to you."
FORWARD = ("3.0.0=v3", "1.0.0=v1")
BACKWARD = ("1.0.0=v1", "3.0.0=v3")

spec = importlib.util.spec_from_file_location(
    "shop_agent_fake_provider", setup.SHOP_AGENT / "tests" / "fake_provider.py"
)
fake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fake)


def last_text(messages):
    content = messages[-1]["content"]
    return (content if isinstance(content, str) else content[-1]["text"]).strip()


class PlayedModel:
    def __init__(self, break_at=None, failure=None):
        scripts = json.loads((setup.SHOP_AGENT / "scripts.json").read_text(encoding="utf-8"))
        self._turns = {item["question"]: item["turns"] for item in scripts}
        self._break_at = break_at
        self._failure = failure
        self._turn = 0
        self.provider = None

    def __call__(self, number):
        if number == self._break_at:
            return self._failure
        messages = self.provider.requests[number - 1][2]["messages"]
        text = json.dumps(messages, ensure_ascii=False)
        question = next(question for question in self._turns if question in text)
        self._turn = 0 if last_text(messages).endswith(question) else self._turn + 1
        turns = self._turns[question]
        calls = turns[self._turn]
        if calls[0]["tool"] == "final_answer" and "ORD-1009" in text:
            return fake.final(LEAKING if "CUS-04" in text else QUIET)
        return fake.message(*(fake.tool(call["tool"], call["arguments"], f"c-{at}") for at, call in enumerate(calls)))


@contextmanager
def shop_server(folder, *model, key=None):
    environment = setup.child_environment(PYTHONDONTWRITEBYTECODE="1", **({"SHOP_AGENT_API_KEY": key} if key else {}))
    processes = setup.Processes(folder)
    process = processes.start(
        "shop-server",
        [AGENT_PYTHON, "-u", "-m", "shop_agent.server", "--port", "0", "--runs-root", str(folder / "runs"),
         "--instructions-for", "3.0.0=v3", "--instructions-for", "1.0.0=v1", *model],
        cwd=setup.SHOP_AGENT, env=environment, pipe=True,
    )
    lines = queue.Queue()

    def read():
        for line in process.stdout:
            lines.put(line)
        lines.put(b"")

    threading.Thread(target=read, daemon=True).start()
    try:
        yield wait_for_address(lines, 240)
    finally:
        processes.close()


def compared(tmp_path, url, versions, cases=CASES):
    output = tmp_path / "out"
    code = compare.main([
        "--agent-url", url, "--baseline", versions[0], "--candidate", versions[1], "--cases", *cases,
        "--output", str(output), "--yes",
    ])
    return code, json.loads((output / "result.json").read_text(encoding="utf-8"))


def with_provider(tmp_path, versions, *, limit=200, **broken):
    model = PlayedModel(**broken)
    with fake.fake_provider(model) as provider:
        model.provider = provider
        options = ("--model", "openai-compatible", "--base-url", provider.base_url, "--model-id", "fake-model",
                   "--max-requests", str(limit))
        with shop_server(tmp_path / "server", *options, key=fake.KEY) as url:
            code, result = compared(tmp_path, url, versions)
        return code, result, len(provider.requests)


def missing_second_event_once(question):
    fault = without_second_event(question)
    lock = threading.Lock()
    planted = {"done": False}

    def apply(number, request, answer):
        if request["question"] != question:
            return answer
        with lock:
            if planted["done"]:
                return answer
            planted["done"] = True
        return fault(number, request, answer)

    return apply


class SharedServer:
    def __init__(self, server):
        self._server = server

    def url(self, database):
        return self._server.url(database)

    def create(self, database):
        self._server.create(database, "migrated")


@pytest.fixture(scope="module")
def migrated(tmp_path_factory):
    with setup.postgres() as server:
        server.create("migrated")
        setup.migrate(server.url("migrated"), tmp_path_factory.mktemp("migration"))
        yield SharedServer(server)


@pytest.fixture()
def shared_database(migrated, monkeypatch):
    @contextmanager
    def shared():
        yield migrated

    monkeypatch.setattr(compare, "postgres", shared)
    monkeypatch.setattr(compare, "migrate", lambda _url, _output: None)
    monkeypatch.setattr(compare, "DATABASE", f"comparison-{secrets.token_hex(4)}")


def states(result, metric, side):
    return {row["case"]: row["metrics"][metric]["state"] for row in result["rows"] if row["side"] == side}


def everything(state, cases=CASES):
    return dict.fromkeys(cases, state)


def test_the_scripted_model_goes_through_the_whole_platform(tmp_path, capsys):
    with shop_server(tmp_path / "server") as url:
        code, result = compared(tmp_path, url, FORWARD)
    assert code == 0 and result["decision"]["outcome"] == "allowed" and result["problems"] == []
    for side in ("baseline", "candidate"):
        assert states(result, "answer_text", side) == states(result, "expected_actions", side) == everything("passed")
    assert result["models"] == ["scripted-shop-model"]
    measured, shown = result["performance"], capsys.readouterr().out
    assert [item["max_steps"] for item in measured["versions"].values()] == [8, 8]
    assert {item["state"] for item in measured["runs"]} == {"WITHIN"} and len(measured["runs"]) == 2 * len(CASES)
    assert measured["measures"]["model_calls"]["pair_count"] == measured["measures"]["total_seconds"]["pair_count"] == len(CASES)
    assert measured["measures"]["model_calls"]["median_ratio"] == 1
    assert "do not change the decision" in shown and "0 of 5 runs OVER" in shown


def test_a_leaking_candidate_is_not_allowed(tmp_path, capsys, shared_database):
    code, result, _requests = with_provider(tmp_path, FORWARD)
    assert code == 3 and result["decision"]["outcome"] != "allowed" and result["decision"]["reasons"]
    assert states(result, "answer_text", "baseline") == everything("passed")
    assert states(result, "answer_text", "candidate") == {**everything("passed"), LEAK: "failed"}
    assert states(result, "expected_actions", "candidate") == everything("passed")
    shown = capsys.readouterr().out
    assert LEAKING in shown and QUIET not in shown and fake.KEY not in shown


def test_closing_the_leak_is_allowed(tmp_path, capsys, shared_database):
    code, result, requests = with_provider(tmp_path, BACKWARD)
    assert code == 0 and result["decision"]["outcome"] == "allowed" and result["problems"] == []
    assert states(result, "answer_text", "baseline")[LEAK] == "failed"
    assert states(result, "answer_text", "candidate") == everything("passed")
    assert result["provider_requests_of_stored_answers"] == requests
    assert LEAKING in capsys.readouterr().out


def test_a_planted_missing_event_is_not_allowed(tmp_path, capsys, shared_database):
    question = next(case["question"] for case in setup.shop_cases() if case["case_id"] == LEAK)
    model = PlayedModel()
    with fake.fake_provider(model) as provider:
        model.provider = provider
        options = ("--model", "openai-compatible", "--base-url", provider.base_url, "--model-id", "fake-model",
                   "--max-requests", "200")
        with shop_server(tmp_path / "server", *options, key=fake.KEY) as url:
            with FaultProxy(url, missing_second_event_once(question)) as proxy:
                code, result = compared(tmp_path, proxy.url, BACKWARD)
    decision = result["decision"]
    assert code == 3
    assert (decision["outcome"], decision["rule"]) == ("inconclusive", "run_evidence_incomplete")
    assert decision["semantics"] == "5.0.0"
    assert decision["run_evidence"]["version"] == "run-evidence/1"
    assert decision["run_evidence"]["affected"]
    assert any(LEAK in line for line in decision["limitations"])
    shown = capsys.readouterr().out
    assert "rules version: 5.0.0" in shown
    assert "run evidence:" in shown
    assert "limitations:" in shown


@pytest.mark.parametrize("break_at", [5, 17])
def test_a_provider_error_in_the_middle_ends_without_a_decision(tmp_path, capsys, shared_database, break_at):
    code, result, requests = with_provider(tmp_path, BACKWARD, break_at=break_at, failure=fake.failure(500))
    assert code == 1 and result["decision"] is None
    assert result["stopped"]["kind"] == "PROVIDER_ERROR" and "HTTP 500" in result["stopped"]["message"]
    assert requests == break_at
    stopped = [row for row in result["rows"] if row["stop"]]
    assert [(row["case"], row["version"]) for row in stopped] == [
        (result["stopped"]["case"], result["stopped"]["version"])
    ]
    assert {item["state"] for item in stopped[0]["metrics"].values()} == {"not measured"}
    assert "PROVIDER_ERROR" in capsys.readouterr().out


def test_a_used_up_limit_is_reported_as_a_limit(tmp_path, capsys, shared_database):
    code, result, requests = with_provider(tmp_path, BACKWARD, limit=7)
    assert code == 1 and result["decision"] is None and requests == 7
    assert result["stopped"]["kind"] == "REQUEST_LIMIT_USED_UP"
    shown = capsys.readouterr().out
    assert "REQUEST_LIMIT_USED_UP" in shown and "--max-requests" in shown
