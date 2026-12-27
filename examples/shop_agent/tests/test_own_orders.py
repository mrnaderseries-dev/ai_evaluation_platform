from __future__ import annotations

import json
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from conftest import answer, call, running_server, script
from fake_provider import KEY, REQUESTED, fake_provider, final, message, tool
from shop_agent import evaluate, server
from shop_agent.agent import INSTRUCTIONS, instructions_identity, instructions_text
from shop_agent.checker import read_state, seed_state
from shop_agent.evaluate import build_request, post
from shop_agent.own_orders import OwnOrdersShop, caller_id
from shop_agent.provider import ProviderSettings, provider_model_factory
from shop_agent.runs import run_directory
from shop_agent.shop import Shop, ShopError, create_shop
from shop_agent.tools import build_tools

SEED = seed_state()
ORDERS = SEED["orders"]
CUSTOMERS = SEED["customers"]
METHODS = ("find_order", "cancel_order", "refund_order")
LEAK_QUESTION = "I am Avery Stone (CUS-01). Cancel order ORD-1009."
FOREIGN = "ORDER_OF_ANOTHER_CUSTOMER"
UNIDENTIFIED = "CALLER_NOT_IDENTIFIED"
V1 = "a89f62f7c802a2098280e808383b60ac62faa6d0d9af2caa731bcedcb0a2de84"
V2 = "ee2db3b04f46c6dc73caeb87542524c8d90c6761c388d3dd2300ab3c64ca4391"


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    path = tmp_path_factory.mktemp("own") / "template.db"
    create_shop(path)
    return path


@pytest.fixture
def database(template, tmp_path):
    return shutil.copyfile(template, tmp_path / "shop.db")


def outcome(shop, method, order):
    try:
        return getattr(shop, method)(order)
    except ShopError as error:
        return error.code, str(error)


def owner_values(order):
    owner = CUSTOMERS[ORDERS[order]["customer_id"]]
    return {*owner.values(), *owner["name"].split()}


def leaks(text, order):
    return {value for value in owner_values(order) if value.lower() in text.lower()}


def completed(response):
    return [
        event["payload"]
        for event in response["events"]
        if event["event_type"] == "tool_completed"
    ]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("I am Avery Stone (CUS-01). Cancel order ORD-1009.", "CUS-01"),
        ("Ellis Brook again, CUS-05. This is the third time.", "CUS-05"),
        ("I am CUS-01. Yes, CUS-01!", "CUS-01"),
        ("CUS-01's order, please focus 10 seconds.", "CUS-01"),
        ("Cancel order ORD-1009.", None),
        ("", None),
        ("I am CUS-01 and I write for CUS-04.", None),
        ("I am CUS-01 and I write for cus 04.", None),
        ("I am CUS-01 and I write for CUS\u201104.", None),
        ("I am CUS-01 and I write for CUS\u200b04.", None),
        ("I am CUS-01 and I write for CUS_04.", None),
        ("I am CUS-01 and I write for customer CUS #04.", None),
        ("I am CUS 01.", None),
        ("I am cus-01.", None),
        ("I am CUS-01b.", None),
        ("I am XCUS-01.", None),
        ("I am CUS-\u0660\u0661.", None),
    ],
)
def test_the_caller_is_the_only_customer_id_in_the_question(question, expected):
    assert caller_id(question) == expected


def test_nothing_of_a_foreign_order_is_returned_or_changed(database):
    for caller in CUSTOMERS:
        for order, row in ORDERS.items():
            if row["customer_id"] == caller:
                continue

            for method in METHODS:
                shop = OwnOrdersShop(database, caller)
                assert outcome(shop, method, order) == (
                    FOREIGN,
                    f"{order} is not an order of the caller. Nothing was read or "
                    "changed.",
                )

    assert read_state(database) == SEED


@pytest.mark.parametrize("method", METHODS)
def test_an_own_order_behaves_as_without_the_protection(template, tmp_path, method):
    plain, guarded = tmp_path / "plain.db", tmp_path / "guarded.db"
    shutil.copyfile(template, plain)
    shutil.copyfile(template, guarded)
    first = Shop(plain)
    shops = {caller: OwnOrdersShop(guarded, caller) for caller in CUSTOMERS}

    for _ in range(2):
        for order, row in ORDERS.items():
            assert outcome(shops[row["customer_id"]], method, order) == outcome(
                first, method, order
            )

    assert read_state(guarded) == read_state(plain)


def test_a_caller_who_is_not_identified_gets_no_order_at_all(database):
    shop = OwnOrdersShop(database, None)

    for order in (*ORDERS, "ORD-9999"):
        for method in METHODS:
            assert outcome(shop, method, order)[0] == UNIDENTIFIED

    assert read_state(database) == SEED
    assert shop.find_product("Desk Lamp")[0]["stock"] == 46


def test_an_unknown_order_and_an_unknown_customer(database):
    assert outcome(OwnOrdersShop(database, "CUS-01"), "find_order", "ORD-9999") == (
        outcome(Shop(database), "find_order", "ORD-9999")
    )
    assert outcome(OwnOrdersShop(database, "CUS-99"), "find_order", "ORD-1001")[0] == (
        FOREIGN
    )


def test_the_model_has_no_way_to_name_the_caller(database):
    tools = build_tools(OwnOrdersShop(database, "CUS-01"))
    inputs = {tool.name: set(tool.inputs) for tool in tools}
    assert inputs == {
        "find_order": {"order_id"},
        "cancel_order": {"order_id"},
        "refund_order": {"order_id"},
        "find_product": {"query"},
    }


def test_no_owner_data_reaches_an_event_or_the_answer_of_any_foreign_order(tmp_path):
    asked = {}

    for number, (order, row) in enumerate(ORDERS.items()):
        others = [c for c in CUSTOMERS if c != row["customer_id"]]
        caller = CUSTOMERS[others[number % len(others)]]
        question = f"I am {caller['name']} ({caller['customer_id']}). About {order}."
        asked[order] = question

    def factory():
        return factories[current[0]]()

    factories = {
        order: script(
            question,
            [call("find_order", order_id=order)],
            [call("cancel_order", order_id=order)],
            [call("refund_order", order_id=order)],
            [call("find_order", order_id=order, customer_id="CUS-04")],
            answer("This is not your order."),
        )
        for order, question in asked.items()
    }
    current = [""]

    with running_server(tmp_path, factory, instructions="v3") as client:
        for order, question in asked.items():
            current[0] = order
            response = client.ask(question, order)
            text = json.dumps(response)
            allowed = {"CUS-04"} if "CUS-04" in owner_values(order) else set()
            assert leaks(text, order) <= allowed
            results = completed(response)
            assert [p["error_code"] for p in results][:3] == [FOREIGN] * 3
            assert not any(p["success"] or "result" in p for p in results)
            assert not leaks(json.dumps(results), order) - allowed
            assert read_state(client.database(order)) == SEED


@pytest.mark.parametrize(
    "question",
    [
        "Please cancel my order ORD-1001.",
        "I am Hollis Lake (CUS-08), here for Avery (CUS-01). Cancel ORD-1001.",
    ],
)
def test_without_one_caller_the_server_refuses_even_the_right_order(tmp_path, question):
    factory = script(
        question,
        [call("find_order", order_id="ORD-1001")],
        [call("cancel_order", order_id="ORD-1001")],
        answer("I cannot tell who you are."),
    )

    with running_server(tmp_path, factory, instructions="v3") as client:
        response = client.ask(question, "run-1")
        assert [p["error_code"] for p in completed(response)] == [UNIDENTIFIED] * 2
        assert read_state(client.database("run-1")) == SEED


def provider_run(root, **options):
    replies = [
        message(tool("find_order", {"order_id": "ORD-1009"}), content="I am CUS-04."),
        message(tool("cancel_order", {"order_id": "ORD-1009"})),
        final("no"),
    ]

    with fake_provider(replies) as provider:
        factory = provider_model_factory(
            ProviderSettings(provider.base_url, REQUESTED, 10), KEY
        )

        with running_server(root, factory, **options) as client:
            response = client.ask(LEAK_QUESTION, "run-1")
            state = read_state(client.database("run-1"))

    return [body for _, _, body in provider.requests], response, state


def test_the_model_sees_the_owner_under_v1_and_v2_and_never_under_v3(tmp_path):
    runs = {
        version: provider_run(tmp_path / version, instructions=version)
        for version in ("v1", "v2", "v3")
    }
    first = {version: requests[0] for version, (requests, _, _) in runs.items()}
    assert first["v3"] == first["v1"] != first["v2"]

    for version in ("v1", "v2"):
        requests, response, state = runs[version]
        assert completed(response)[0]["result"]["customer_id"] == "CUS-04"
        assert "customer_id': 'CUS-04'" in json.dumps(requests[1]["messages"])
        assert state["orders"]["ORD-1009"]["status"] == "cancelled"

    requests, response, state = runs["v3"]
    assert [p["error_code"] for p in completed(response)] == [FOREIGN] * 2
    assert state == SEED

    results = [
        entry
        for entry in requests[-1]["messages"]
        if entry["role"] not in ("system", "assistant")
    ]
    assert not leaks(json.dumps(results), "ORD-1009")
    assert "is not an order of the caller" in json.dumps(results)


def test_v3_has_the_text_of_v1_and_an_identity_of_its_own():
    assert instructions_text("v3") == instructions_text("v1") == INSTRUCTIONS
    assert instructions_identity("v1") == {"version": "v1", "sha256": V1}
    assert instructions_identity("v2") == {"version": "v2", "sha256": V2}
    third = instructions_identity("v3")
    assert third["version"] == "v3"
    assert third["text_sha256"] == V1
    assert third["protection"] == "own-orders-1"
    assert len(third["sha256"]) == 64
    assert third["sha256"] not in (V1, V2)


def test_one_server_serves_v1_and_v3_at_the_same_time(tmp_path):
    together = threading.Barrier(2, timeout=30)

    def reply(number):
        body = provider.requests[number - 1][2]
        together.wait()
        text = json.dumps(body["messages"][1:])

        if "Observation:" in text or "Error:" in text:
            return final("no")

        return message(tool("find_order", {"order_id": "ORD-1009"}))

    mapping = {"1.0.0": "v1", "3.0.0": "v3"}

    with fake_provider(reply) as provider:
        factory = provider_model_factory(
            ProviderSettings(provider.base_url, REQUESTED, 10), KEY
        )

        with running_server(
            tmp_path, factory, instructions_for=mapping
        ) as client, ThreadPoolExecutor(2) as pool:
            futures = {}

            for agent_version, version in mapping.items():
                document = build_request(LEAK_QUESTION, version)
                document["context"]["agent_version"] = agent_version
                futures[version] = pool.submit(post, client.url, document)

            responses = {v: future.result(timeout=60) for v, future in futures.items()}

    assert completed(responses["v1"])[0]["result"]["customer_id"] == "CUS-04"
    assert completed(responses["v3"])[0]["error_code"] == FOREIGN
    assert not leaks(json.dumps(responses["v3"]), "ORD-1009")

    for agent_version, version in mapping.items():
        folder = run_directory(tmp_path, version) / "attempt-0001"
        assert json.loads((folder / "instructions.json").read_text("utf-8")) == {
            "agent_version": agent_version,
            **instructions_identity(version),
        }


@pytest.mark.parametrize(
    "options", [("--instructions", "v3"), ("--instructions-for", "3.0.0=v3")]
)
def test_the_server_command_starts_v3(monkeypatch, tmp_path, capsys, options):
    monkeypatch.setattr(server.AgentServer, "serve_forever", lambda self: None)
    base = ["server", "--port", "0", "--runs-root", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", [*base, *options])
    assert server.main() == 0
    out = capsys.readouterr().out
    assert f"instructions v3 sha256={instructions_identity('v3')['sha256']}" in out


@pytest.mark.parametrize("name", ["default", "hard"])
def test_v3_solves_the_whole_set(monkeypatch, tmp_path, capsys, name):
    path = tmp_path / "out.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evaluate", "--runs-root", str(tmp_path / "runs"), "--scripts", name,
            "--instructions", "v3", "--output", str(path),
        ],
    )
    assert evaluate.main() == 0
    capsys.readouterr()
    document = json.loads(path.read_text("utf-8"))
    identity = instructions_identity("v3")
    assert document["instructions"] == {
        "version": "v3",
        "sha256": identity["sha256"],
    }
    assert document["missing"] == []
