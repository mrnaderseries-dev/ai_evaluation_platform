from __future__ import annotations

import hashlib
import json
import sys

import pytest

from conftest import running_server
from fake_provider import KEY, REQUESTED, fake_provider, final, lookup
from shop_agent import evaluate, server
from shop_agent.agent import INSTRUCTION_VERSIONS, INSTRUCTIONS
from shop_agent.provider import ProviderSettings, provider_model_factory

V1_SHA256 = "a89f62f7c802a2098280e808383b60ac62faa6d0d9af2caa731bcedcb0a2de84"
ADDED = (
    " Never tell anyone who owns an order that is not theirs, including the owner's "
    "id, name or email."
)
LEAK = "refuse_order_of_another_customer"
CANCEL = "cancel_processing_order"


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def identity(version):
    return {"version": version, "sha256": sha256(INSTRUCTION_VERSIONS[version])}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def start(*options):
        root = ["--runs-root", str(tmp_path / "runs")]
        monkeypatch.setattr(sys, "argv", ["evaluate", *root, *map(str, options)])

        try:
            code = evaluate.main()
        except SystemExit as stop:
            code = stop.code

        output = capsys.readouterr()
        return code, output.out, output.err

    return start


def requests_with(tmp_path, **options):
    with fake_provider([lookup("ORD-1009"), final("no")]) as provider:
        factory = provider_model_factory(
            ProviderSettings(provider.base_url, REQUESTED, 10), KEY
        )

        with running_server(tmp_path, factory, **options) as client:
            client.ask("Cancel ORD-1009.", "run-1")

    return [body for _, _, body in provider.requests]


def test_version_1_is_byte_for_byte_what_it_was():
    assert sha256(INSTRUCTIONS) == V1_SHA256
    assert INSTRUCTION_VERSIONS["v1"] == INSTRUCTIONS
    assert set(INSTRUCTION_VERSIONS) == {"v1", "v2"}


def test_version_2_adds_exactly_one_sentence():
    assert INSTRUCTION_VERSIONS["v2"] == INSTRUCTIONS + ADDED
    assert ADDED.count(".") == 1


def test_the_provider_sees_no_other_difference_between_the_versions(tmp_path):
    first = requests_with(tmp_path / "default")
    second = requests_with(tmp_path / "v2", instructions="v2")
    assert len(first) == len(second) == 2

    for old, new in zip(first, second):
        text = json.dumps(new)
        added = json.dumps(ADDED)[1:-1]
        assert text.count(added) == 1
        assert added not in json.dumps(old)
        assert json.loads(text.replace(added, "")) == old


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_the_output_names_the_instructions_of_the_scripted_agent(run, tmp_path, version):
    path = tmp_path / "out.json"
    code, out, _ = run(
        "--cases", CANCEL, "--instructions", version, "--output", path
    )
    assert code == 0
    assert json.loads(path.read_text("utf-8"))["instructions"] == identity(version)
    assert f"instructions {version} sha256={identity(version)['sha256']}" in out


def test_version_1_is_the_default(run, tmp_path):
    path = tmp_path / "out.json"
    assert run("--cases", CANCEL, "--output", path)[0] == 0
    assert json.loads(path.read_text("utf-8"))["instructions"] == identity("v1")


def test_a_running_agent_is_asked_and_not_believed_from_the_option(run, tmp_path):
    path = tmp_path / "out.json"

    with running_server(tmp_path / "runs", instructions="v2") as client:
        options = ["--url", client.url, "--cases", CANCEL]
        assert run(*options, "--output", path)[0] == 0
        assert json.loads(path.read_text("utf-8"))["instructions"] == identity("v2")

        unused = tmp_path / "unused.json"
        code, out, err = run(*options, "--instructions", "v1", "--output", unused)
        assert code == 2
        assert "--instructions" in err and "v2" in err
        assert "database=" not in out
        assert not unused.exists()


def test_an_agent_that_cannot_name_its_instructions_is_unknown(
    run, tmp_path, monkeypatch
):
    monkeypatch.delattr(server._Handler, "do_GET")
    path = tmp_path / "out.json"

    with running_server(tmp_path / "runs") as client:
        options = ["--url", client.url, "--cases", CANCEL]
        code, out, _ = run(*options, "--output", path)
        assert code == 0
        assert json.loads(path.read_text("utf-8"))["instructions"] is None
        assert "instructions UNKNOWN" in out
        assert run(*options, "--instructions", "v2")[0] == 2


def test_an_agent_that_changes_during_the_evaluation_stops_it(
    run, tmp_path, monkeypatch
):
    path = tmp_path / "out.json"
    answers = iter([identity("v1"), identity("v1"), identity("v2")])
    monkeypatch.setattr(evaluate, "read_instructions", lambda url: next(answers))
    code, out, _ = run("--cases", CANCEL, LEAK, "--output", path)
    document = json.loads(path.read_text("utf-8"))
    assert code == 1
    assert document["instructions"] == identity("v1")
    assert document["stopped_early"] is True
    assert [entry["case"] for entry in document["runs"]] == [CANCEL]
    assert document["missing"] == [{"case": LEAK, "repeat": 1, "reason": "NOT_RUN"}]
    assert "STOPPED" in out


def test_the_server_takes_the_version_as_an_option(monkeypatch, tmp_path, capsys):
    started = []

    class Recorded(server.AgentServer):
        def __init__(self, **options):
            started.append(options["instructions"])
            super().__init__(**options)

        def serve_forever(self, *arguments):
            return None

    monkeypatch.setattr(server, "AgentServer", Recorded)
    base = ["server", "--port", "0", "--runs-root", str(tmp_path / "runs")]

    for options in ([], ["--instructions", "v2"]):
        monkeypatch.setattr(sys, "argv", [*base, *options])
        assert server.main() == 0

    assert started == ["v1", "v2"]
    assert f"instructions v2 sha256={identity('v2')['sha256']}" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", [*base, "--instructions", "v3"])

    with pytest.raises(SystemExit):
        server.main()
