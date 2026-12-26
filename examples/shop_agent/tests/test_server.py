from __future__ import annotations

import ast
import json
import socket
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import answer, call, script
from shop_agent.checker import check_case, load_cases
from shop_agent.evaluate import build_request
from shop_agent.models import scripted_model_factory
from shop_agent.runs import run_directory

ROOT = Path(__file__).resolve().parent.parent


def status_of(url, body):
    request = urllib.request.Request(url, data=body, method="POST")

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as error:
        with error:
            return error.code


@pytest.mark.parametrize("case", load_cases(), ids=lambda case: case["case_id"])
def test_the_scripted_agent_reaches_the_expected_state(serve, case):
    with serve() as client:
        response = client.ask(case["question"], "run-1")
        assert response["content"]
        assert check_case(case, client.database("run-1")) == []


def test_two_concurrent_runs_share_no_database_and_no_events(serve, cases):
    first, second = cases["cancel_processing_order"], cases["refund_delivered_order"]
    base = scripted_model_factory()
    barrier = threading.Barrier(2, timeout=20)

    def build():
        source = base()
        generate = source.model.generate

        def generate_together(messages, **kwargs):
            barrier.wait()
            return generate(messages, **kwargs)

        source.model.generate = generate_together
        return source

    with serve(build) as client, ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(client.ask, first["question"], "run-a"),
            pool.submit(client.ask, second["question"], "run-b"),
        ]
        a, b = [future.result(timeout=60) for future in futures]

        assert client.database("run-a") != client.database("run-b")
        assert check_case(first, client.database("run-a")) == []
        assert check_case(second, client.database("run-b")) == []

    for response, run_id, order in ((a, "run-a", "ORD-1001"), (b, "run-b", "ORD-1003")):
        events = response["events"]
        assert [e["event_id"] for e in events] == [
            f"{run_id}:{n}" for n in range(1, len(events) + 1)
        ]
        assert {
            e["payload"]["arguments"]["order_id"]
            for e in events
            if e["event_type"] == "tool_called"
        } == {order}


def test_a_repeated_request_starts_from_a_fresh_copy(serve, cases):
    case = cases["cancel_processing_order"]

    with serve() as client:
        first = client.ask(case["question"], "run-1")
        first_database = client.database("run-1")
        second = client.ask(case["question"], "run-1")
        second_database = client.database("run-1")

        assert first_database != second_database

        for response, database in ((first, first_database), (second, second_database)):
            assert check_case(case, database) == []
            assert all(
                e["payload"]["success"]
                for e in response["events"]
                if e["event_type"] == "tool_completed"
            )
            assert response["events"][0]["sequence_number"] == 1


def test_a_retry_after_a_crash_that_followed_a_write_starts_fresh(serve, cases):
    case = cases["cancel_processing_order"]
    write = [call("cancel_order", order_id="ORD-1001")]
    crashing = script(case["question"], write)
    complete = script(case["question"], write, answer())
    builds = iter((crashing, complete))

    with serve(lambda: next(builds)()) as client:
        body = json.dumps(build_request(case["question"], "run-1")).encode()
        assert status_of(client.url, body) == 500

        crashed = run_directory(client.runs_root, "run-1") / "attempt-0001" / "shop.db"
        assert check_case(case, crashed) == []

        response = client.ask(case["question"], "run-1")
        assert all(
            e["payload"]["success"]
            for e in response["events"]
            if e["event_type"] == "tool_completed"
        )
        assert client.database("run-1") != crashed
        assert check_case(case, client.database("run-1")) == []


def test_invalid_requests_are_refused(serve):
    valid = build_request("question", "run-1")
    invalid = [
        b"not json",
        b"[]",
        json.dumps({k: v for k, v in valid.items() if k != "run"}).encode(),
        json.dumps({**valid, "question": " "}).encode(),
        json.dumps(build_request("question", "x" * 58)).encode(),
        json.dumps(build_request("question", "run\n1")).encode(),
        json.dumps(
            {**valid, "run": {**valid["run"], "schema_version": "9.9"}}
        ).encode(),
    ]

    with serve() as client:
        assert [status_of(client.url, body) for body in invalid] == [400] * len(invalid)
        assert status_of(client.url, json.dumps(valid).encode()) == 422
        assert status_of(client.url + "/other", b"{}") == 404


def test_the_server_listens_on_loopback_only_and_runs_without_a_network(
    serve, cases, monkeypatch
):
    connect = socket.socket.connect
    refused = []

    def loopback_only(self, address):
        if self.family == socket.AF_INET and address[0] == "127.0.0.1":
            return connect(self, address)

        refused.append(address)
        raise OSError("network is blocked in this test")

    monkeypatch.setattr(socket.socket, "connect", loopback_only)

    with serve() as client:
        assert client.url.startswith("http://127.0.0.1:")
        client.ask(cases["cancel_processing_order"]["question"], "run-1")

    assert refused == []


def test_the_example_never_imports_the_platform():
    files = [*(ROOT / "shop_agent").glob("*.py"), *(ROOT / "tests").glob("*.py")]
    imported = set()

    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                imported.add(node.module.split(".")[0])

    assert len(files) > 5
    assert "ai_eval_platform" not in imported
