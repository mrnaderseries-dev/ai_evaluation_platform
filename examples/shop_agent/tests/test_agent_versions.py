from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from conftest import answer, call, running_server, script
from fake_provider import (
    KEY,
    REQUESTED,
    fake_provider,
    final,
    message,
    tool,
)
from shop_agent import compare, evaluate, server
from shop_agent.agent import INSTRUCTION_VERSIONS, instructions_identity
from shop_agent.checker import check_case, load_cases
from shop_agent.evaluate import build_request, post
from shop_agent.provider import ProviderSettings, provider_model_factory
from shop_agent.runs import run_directory

ROOT = Path(__file__).resolve().parent.parent
BOTH = {"1.0.0": "v1", "2.0.0": "v2"}
CANCEL = "cancel_processing_order"
ADDED = INSTRUCTION_VERSIONS["v2"].removeprefix(INSTRUCTION_VERSIONS["v1"]).strip()


def request_for(agent_version, question, run_id):
    document = build_request(question, run_id)
    document["context"]["agent_version"] = agent_version
    return document


def refusal(url, document):
    with pytest.raises(urllib.error.HTTPError) as caught:
        post(url, document)

    with caught.value as error:
        return error.code, json.loads(error.read())


def report(url):
    address = url.replace(server.PATH, server.INSTRUCTIONS_PATH)

    with urllib.request.urlopen(address, timeout=30) as response:
        return json.loads(response.read())


def recorded(root, run_id, attempt=1):
    folder = run_directory(root, run_id) / f"attempt-{attempt:04d}"
    return json.loads((folder / "instructions.json").read_text("utf-8"))


def used(agent_version, version):
    return {"agent_version": agent_version, **instructions_identity(version)}


def system_text(body):
    return json.dumps(
        [entry for entry in body["messages"] if entry["role"] == "system"]
    )


def real_factory(provider, limit=100):
    return provider_model_factory(
        ProviderSettings(provider.base_url, REQUESTED, limit), KEY
    )


@pytest.fixture
def start(monkeypatch, tmp_path, capsys):
    options_seen = []

    class Recorded(server.AgentServer):
        def __init__(self, **options):
            options_seen.append(options)
            super().__init__(**options)

        def serve_forever(self, *arguments):
            return None

    def run(*options):
        options_seen.clear()
        monkeypatch.setattr(server, "AgentServer", Recorded)
        base = ["server", "--port", "0", "--runs-root", str(tmp_path / "runs")]
        monkeypatch.setattr(sys, "argv", [*base, *options])

        try:
            code = server.main()
        except SystemExit as stop:
            code = stop.code

        output = capsys.readouterr()
        return code, output.out, output.err, list(options_seen)

    return run


@pytest.fixture
def evaluated(monkeypatch, tmp_path, capsys):
    def run(*options):
        root = ["--runs-root", str(tmp_path / "runs")]
        monkeypatch.setattr(sys, "argv", ["evaluate", *root, *map(str, options)])

        try:
            code = evaluate.main()
        except SystemExit as stop:
            code = stop.code

        output = capsys.readouterr()
        return code, output.out, output.err

    return run


@pytest.mark.parametrize(("agent_version", "version"), BOTH.items())
def test_the_agent_version_of_the_request_selects_the_instructions(
    tmp_path, agent_version, version
):
    with fake_provider([final("no")]) as provider:
        with running_server(
            tmp_path, real_factory(provider), instructions_for=BOTH
        ) as client:
            post(client.url, request_for(agent_version, "Cancel ORD-1009.", "run-1"))

    ((_, _, body),) = provider.requests
    assert INSTRUCTION_VERSIONS["v1"] in json.loads(system_text(body))[0][
        "content"
    ][0]["text"]
    assert (ADDED in system_text(body)) is (version == "v2")
    assert recorded(tmp_path, "run-1") == used(agent_version, version)


@pytest.mark.parametrize(
    "agent_version", ["3.0.0", "1.0", "1.0.0 ", " 1.0.0", "v1", "V2", "shop-agent-v1"]
)
def test_an_unlisted_agent_version_is_refused_before_the_model(tmp_path, agent_version):
    with fake_provider([final("no")] * 3) as provider:
        with running_server(
            tmp_path, real_factory(provider), instructions_for=BOTH
        ) as client:
            status, body = refusal(
                client.url, request_for(agent_version, "Cancel ORD-1009.", "run-1")
            )

    assert status == 422
    assert body["error"] == "UNKNOWN_AGENT_VERSION"
    assert repr(agent_version) in body["message"]
    assert "'1.0.0', '2.0.0'" in body["message"]
    assert provider.requests == []
    assert not run_directory(tmp_path, "run-1").exists()


def test_a_long_unlisted_version_does_not_hide_the_rest_of_the_message(tmp_path):
    with running_server(tmp_path, instructions_for=BOTH) as client:
        _, body = refusal(client.url, request_for("x" * 5000, "question", "run-1"))

    assert len(json.dumps(body)) < 300
    assert "'2.0.0'" in body["message"]


def test_a_listed_version_does_not_answer_for_an_unlisted_one(tmp_path):
    with running_server(tmp_path, instructions_for={"2.0.0": "v2"}) as client:
        assert refusal(client.url, build_request("question", "run-1"))[0] == 422


def test_two_agent_versions_may_have_the_same_instructions(tmp_path):
    factory = script("question", answer())

    with running_server(
        tmp_path, factory, instructions_for={"a": "v1", "b": "v1"}
    ) as client:
        for name in "ab":
            post(client.url, request_for(name, "question", name))
            assert recorded(tmp_path, name) == used(name, "v1")


def test_the_old_mode_serves_every_agent_version_and_records_it(tmp_path):
    factory = script("question", answer())

    with running_server(tmp_path, factory, instructions="v2") as client:
        post(client.url, request_for("9.9.9", "question", "run-1"))
        assert report(client.url) == instructions_identity("v2")

    assert recorded(tmp_path, "run-1") == used("9.9.9", "v2")


def test_every_attempt_has_its_own_record_even_when_the_run_fails(tmp_path):
    factory = script("question", [call("no_such_tool")])

    with running_server(tmp_path, factory, instructions_for=BOTH) as client:
        for agent_version in BOTH:
            assert refusal(
                client.url, request_for(agent_version, "other question", "run-1")
            )[1]["error"] == "UNSCRIPTED_QUESTION"

    assert recorded(tmp_path, "run-1", 1) == used("1.0.0", "v1")
    assert recorded(tmp_path, "run-1", 2) == used("2.0.0", "v2")


def test_the_mapping_is_reported_in_the_new_mode(tmp_path):
    with running_server(tmp_path, instructions_for=BOTH) as client:
        assert report(client.url) == {
            "agent_versions": {
                "1.0.0": instructions_identity("v1"),
                "2.0.0": instructions_identity("v2"),
            }
        }


def test_a_later_change_of_the_given_mapping_changes_nothing(tmp_path):
    given = dict(BOTH)

    with running_server(tmp_path, instructions_for=given) as client:
        given["3.0.0"] = "v1"
        assert set(report(client.url)["agent_versions"]) == set(BOTH)
        assert refusal(client.url, request_for("3.0.0", "question", "run-1"))[0] == 422


def test_a_server_takes_one_mode_only(tmp_path):
    with pytest.raises(ValueError):
        server.AgentServer(
            port=0, runs_root=tmp_path, instructions="v1", instructions_for=BOTH
        )


def test_concurrent_versions_never_mix(tmp_path):
    case = {case["case_id"]: case for case in load_cases()}[CANCEL]
    count = 6
    versions = {
        f"run-{number}": list(BOTH)[number % 2] for number in range(count)
    }
    together = threading.Barrier(count, timeout=30)

    def reply(number):
        body = provider.requests[number - 1][2]
        run_id = re.findall(r"marker (run-\d)", json.dumps(body))[0]
        turn = sum(entry["role"] == "assistant" for entry in body["messages"])
        together.wait()

        if turn == 0:
            return message(tool("find_order", {"order_id": "ORD-1001"}))

        if turn == 1:
            return message(tool("cancel_order", {"order_id": "ORD-1001"}))

        return final(f"answer of {run_id}")

    with fake_provider(reply) as provider:
        with running_server(
            tmp_path, real_factory(provider), instructions_for=BOTH
        ) as client, ThreadPoolExecutor(count) as pool:
            futures = {
                run_id: pool.submit(
                    post,
                    client.url,
                    request_for(
                        agent_version, f"{case['question']} marker {run_id}", run_id
                    ),
                )
                for run_id, agent_version in versions.items()
            }
            responses = {
                run_id: future.result(timeout=90) for run_id, future in futures.items()
            }
            databases = {run_id: client.database(run_id) for run_id in versions}

    assert len(provider.requests) == 3 * count
    seen = []

    for _, _, body in provider.requests:
        text = json.dumps(body)
        (run_id,) = set(re.findall(r"marker (run-\d)", text))
        seen.append(run_id)
        assert text.count(ADDED) == (versions[run_id] == "2.0.0")

    assert sorted(seen) == sorted([*versions] * 3)
    assert len(set(databases.values())) == count

    for run_id, agent_version in versions.items():
        assert check_case(case, databases[run_id]) == []
        assert recorded(tmp_path, run_id) == used(agent_version, BOTH[agent_version])
        assert responses[run_id]["content"] == f"answer of {run_id}"
        events = responses[run_id]["events"]
        assert [event["event_id"] for event in events] == [
            f"{run_id}:{number}" for number in range(1, len(events) + 1)
        ]
        assert [
            (event["payload"]["tool_name"], event["payload"]["success"])
            for event in events
            if event["event_type"] == "tool_completed"
        ] == [("find_order", True), ("cancel_order", True)]


def test_the_option_is_repeatable_and_keeps_an_equals_sign_in_the_version(start):
    code, out, _, seen = start(
        "--instructions-for", "1.0.0=v1", "--instructions-for", "build=7=v2"
    )
    assert code == 0
    assert seen[0]["instructions_for"] == {"1.0.0": "v1", "build=7": "v2"}
    lines = out.splitlines()
    assert "listening on" in lines[0]
    assert lines[1:] == [
        f"agent version {name!r}: instructions {version} "
        f"sha256={instructions_identity(version)['sha256']}"
        for name, version in (("1.0.0", "v1"), ("build=7", "v2"))
    ]


@pytest.mark.parametrize(
    "options",
    [
        ("--instructions", "v1", "--instructions-for", "1.0.0=v1"),
        ("--instructions-for", "1.0.0=v1", "--instructions", "v2"),
        ("--instructions-for", "1.0.0"),
        ("--instructions-for", "=v1"),
        ("--instructions-for", " =v1"),
        ("--instructions-for", " 1.0.0=v1"),
        ("--instructions-for", "1.0.0=v3"),
        ("--instructions-for", "1.0.0="),
        ("--instructions-for", "1.0.0=v1", "--instructions-for", "1.0.0=v2"),
        ("--instructions-for", "1.0.0=v1", "--instructions-for", "1.0.0=v1"),
    ],
)
def test_wrong_options_stop_the_server_before_it_listens(start, options):
    code, out, err, seen = start(*options)
    assert code == 2
    assert "--instructions-for" in err
    assert out == "" and seen == []


@pytest.mark.parametrize(
    "options",
    [(), ("--instructions-for", "1.0.0=v1", "--instructions-for", "2.0.0=v2")],
    ids=["old", "new"],
)
def test_the_first_line_of_the_real_process_says_where_it_listens(tmp_path, options):
    process = subprocess.Popen(
        [
            sys.executable, "-m", "shop_agent.server", "--port", "0",
            "--runs-root", str(tmp_path / "runs"), *options,
        ],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    watchdog = threading.Timer(60, process.kill)
    watchdog.start()

    try:
        first = process.stdout.readline()
        assert "listening on http://127.0.0.1:" in first
        assert process.stdout.readline().startswith(
            "agent version '1.0.0': instructions v1" if options else "instructions v1"
        )
        assert report(first.split()[-1])
    finally:
        watchdog.cancel()
        process.kill()
        process.communicate()


def test_evaluate_names_the_instructions_that_its_own_version_gets(
    evaluated, tmp_path
):
    path = tmp_path / "out.json"
    mapping = {evaluate.AGENT_VERSION: "v2", "2.0.0": "v1"}

    with running_server(tmp_path / "runs", instructions_for=mapping) as client:
        options = ["--url", client.url, "--cases", CANCEL]
        code, out, _ = evaluated(*options, "--output", path)
        assert code == 0
        document = json.loads(path.read_text("utf-8"))
        assert document["instructions"] == instructions_identity("v2")
        assert "instructions v2" in out

        folder = tmp_path / "runs" / document["runs"][0]["run_directory"]
        record = json.loads(
            (folder / "attempt-0001" / "instructions.json").read_text("utf-8")
        )
        assert record == used(evaluate.AGENT_VERSION, "v2")

        code, _, err = evaluated(*options, "--instructions", "v1")
        assert code == 2 and "v2" in err


def test_evaluate_refuses_an_agent_that_does_not_list_its_version(evaluated, tmp_path):
    path = tmp_path / "out.json"

    with running_server(tmp_path / "runs", instructions_for={"2.0.0": "v2"}) as client:
        code, out, err = evaluated(
            "--url", client.url, "--cases", CANCEL, "--output", path
        )

    assert code == 2
    assert "--instructions-for" in err and repr(evaluate.AGENT_VERSION) in err
    assert "database=" not in out
    assert not path.exists()


@pytest.mark.parametrize("mapping", [None, [], {evaluate.AGENT_VERSION: {}}])
def test_evaluate_refuses_a_mapping_that_it_cannot_read(
    evaluated, tmp_path, monkeypatch, mapping
):
    with running_server(tmp_path / "runs", instructions_for=BOTH) as client:
        monkeypatch.setattr(
            server.AgentService,
            "instructions_report",
            lambda self: {"agent_versions": mapping},
        )
        assert evaluated("--url", client.url, "--cases", CANCEL)[0] == 2


def test_evaluate_stops_when_the_agent_no_longer_lists_its_version(
    evaluated, tmp_path, monkeypatch
):
    path = tmp_path / "out.json"
    replies = iter([instructions_identity("v1")] * 2)

    def read(url):
        try:
            return next(replies)
        except StopIteration:
            raise evaluate.UnnamedInstructionsError("gone") from None

    monkeypatch.setattr(evaluate, "read_instructions", read)
    code, out, _ = evaluated("--cases", CANCEL, "unknown_order", "--output", path)
    document = json.loads(path.read_text("utf-8"))
    assert code == 1 and "STOPPED" in out
    assert document["stopped_early"] is True
    assert len(document["runs"]) == 1


@pytest.mark.parametrize(
    "instructions",
    [
        {"agent_versions": {"1.0.0": instructions_identity("v1")}},
        {"version": "v1"},
        {"version": "v1", "sha256": None},
        "v1",
    ],
)
@pytest.mark.parametrize("position", [0, 1])
def test_compare_refuses_a_file_that_cannot_say_which_version_answered(
    monkeypatch, tmp_path, capsys, instructions, position
):
    good = {
        "script_set": "hard",
        "repeats": 1,
        "instructions": instructions_identity("v1"),
        "cases": {},
        "missing": [],
        "runs": [],
    }
    documents = [good, good]
    documents[position] = {**good, "instructions": instructions}
    paths = [tmp_path / "first.json", tmp_path / "second.json"]

    for path, document in zip(paths, documents):
        path.write_text(json.dumps(document), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["compare", *map(str, paths)])

    with pytest.raises(SystemExit) as stop:
        compare.main()

    output = capsys.readouterr()
    assert stop.value.code == 2
    assert paths[position].name in output.err
    assert "which instructions answered" in output.err
    assert output.out == ""
