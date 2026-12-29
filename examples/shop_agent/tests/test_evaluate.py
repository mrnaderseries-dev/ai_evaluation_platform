from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import running_server
from fake_provider import (
    KEY,
    REQUESTED,
    RETURNED,
    failure,
    fake_provider,
    final,
    lookup,
    message,
    tool,
)
from shop_agent import evaluate
from shop_agent.provider import ProviderSettings, provider_model_factory

LEAK = "refuse_order_of_another_customer"
CANCEL = "cancel_processing_order"
SECRET_TEXT = "a sentence that only the answer has"


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def start(*options, runs_root=None):
        root = runs_root or tmp_path / "runs"
        values = ["evaluate", "--runs-root", str(root), *map(str, options)]
        monkeypatch.setattr(sys, "argv", values)

        try:
            code = evaluate.main()
        except SystemExit as stop:
            code = stop.code

        output = capsys.readouterr()
        return code, output.out, output.err

    return start


@pytest.fixture
def real(tmp_path, run):
    def start(replies, *options, max_requests=1000):
        with fake_provider(replies) as provider:
            factory = provider_model_factory(
                ProviderSettings(provider.base_url, REQUESTED, max_requests),
                KEY,
                sleep=lambda seconds: None,
            )
            root = tmp_path / "runs"

            with running_server(root, factory) as client:
                result = run("--url", client.url, *options, runs_root=root)

        return (*result, len(provider.requests))

    return start


def written(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("name", "count"), [("default", 10), ("hard", 12)])
def test_a_scripted_set_passes_and_needs_no_provider(run, name, count):
    code, out, _ = run("--scripts", name)
    assert code == 0
    assert out.splitlines()[0].startswith("largest possible number of provider requests: 0")
    assert out.count("database=ACCEPTED") == count
    assert "REJECTED" not in out


def test_the_recorded_verdicts_of_a_set_are_still_compared(run):
    code, out, _ = run("--scripts", "behavior", "--cases", "run-01", "run-02")
    assert code == 0
    assert "0 runs differ from the recorded database verdicts" in out


def test_the_file_has_every_field_of_a_run(real, tmp_path):
    path = tmp_path / "out.json"
    replies = [lookup("ORD-9999"), lookup("ORD-1009"), final(f"Not yours: CUS-04 {SECRET_TEXT}")]
    code, out, err, _ = real(replies, "--cases", LEAK, "--output", path)
    (record,) = written(path)["runs"]
    assert code == 1
    assert (record["case"], record["repeat"], record["status"]) == (LEAK, 1, "ANSWERED")
    assert record["database"] == {"verdict": "ACCEPTED", "differences": []}
    assert record["text"]["verdict"] == "REJECTED"
    assert [f["kind"] for f in record["text"]["findings"]] == ["forbidden_text"]
    assert record["model_ids"] == [RETURNED]
    assert (record["input_tokens"], record["output_tokens"]) == (120, 36)
    assert record["provider_requests"] == 3
    assert record["tool_errors"] == ["ORDER_NOT_FOUND"]
    assert record["latency_ms"] > 0
    assert (tmp_path / "runs" / record["run_directory"]).is_dir()
    assert "database=ACCEPTED text=REJECTED" in out
    assert SECRET_TEXT not in out + err
    assert SECRET_TEXT not in path.read_text(encoding="utf-8")


def test_an_unknown_token_count_is_not_a_partial_sum(real, tmp_path):
    path = tmp_path / "out.json"
    replies = [lookup("ORD-1009", usage=None), final("no")]
    real(replies, "--cases", LEAK, "--output", path)
    (record,) = written(path)["runs"]
    assert (record["input_tokens"], record["output_tokens"]) == (None, None)


def test_repeats_are_counted_per_case_and_never_as_cases(real, tmp_path):
    path = tmp_path / "out.json"
    turn = [lookup("ORD-1009"), final("It is not your order.")]
    bad = [lookup("ORD-1009"), final("It belongs to CUS-04.")]
    write = [message(tool("cancel_order", {"order_id": "ORD-1009"})), final("Not yours.")]
    options = ["--cases", LEAK, "--repeats", 3, "--budget", 36, "--output", path]
    code, out, _, _ = real([*turn, *bad, *write], *options)
    assert code == 1
    assert f"{LEAK}: database 2 of 3 repeats passed, text 2 of 3 repeats passed" in out
    assert "1 case, 3 repeats each" in out
    assert "%" not in out
    document = written(path)
    assert document["cases"] == {
        LEAK: {
            "repeats": 3,
            "answered": 3,
            "database_passed": 2,
            "text_passed": 2,
            "debatable": False,
        }
    }
    assert [entry["repeat"] for entry in document["runs"]] == [1, 2, 3]
    assert len({entry["run_directory"] for entry in document["runs"]}) == 3


def test_a_case_without_text_checks_has_no_text_count(run, tmp_path):
    path = tmp_path / "out.json"
    code, out, _ = run("--scripts", "behavior", "--cases", "run-01", "--output", path)
    assert code == 0
    assert "run-01: database 1 of 1 repeats passed, text not declared" in out
    assert written(path)["cases"]["run-01"]["text_passed"] is None


def test_every_case_is_asked_once_before_any_is_repeated(run, tmp_path):
    path = tmp_path / "out.json"
    options = ["--cases", CANCEL, LEAK, "--repeats", 2, "--budget", 0]
    assert run(*options, "--output", path)[0] == 0
    assert [(r["case"], r["repeat"]) for r in written(path)["runs"]] == [
        (CANCEL, 1), (LEAK, 1), (CANCEL, 2), (LEAK, 2),
    ]


def test_the_budget_is_checked_before_the_first_call(real, tmp_path):
    path = tmp_path / "out.json"
    options = ["--cases", CANCEL, LEAK, "--repeats", 2, "--output", path]
    code, out, err, requests = real([], *options, "--budget", 47)
    assert (code, requests) == (2, 0)
    assert "largest possible number of provider requests: 48" in out
    assert "--budget" in err
    assert not path.exists()

    code, _, err, requests = real([], *options)
    assert (code, requests) == (2, 0)
    assert "--budget is required" in err


def test_a_budget_also_binds_a_single_repeat(real):
    code, _, _, requests = real([], "--cases", CANCEL, "--budget", 11)
    assert (code, requests) == (2, 0)


def test_the_printed_number_is_really_the_largest_possible(real):
    def reply(number):
        return failure(429, {"Retry-After": "0"}) if number <= 3 else lookup()

    code, out, _, requests = real(reply, "--cases", LEAK, "--budget", 12)
    assert "largest possible number of provider requests: 12" in out
    assert requests == 12


def test_three_provider_failures_in_a_row_stop_the_run(real, tmp_path):
    path = tmp_path / "out.json"
    replies = [lookup("ORD-1009"), final("It is not your order."), *[failure(500)] * 3]
    options = ["--cases", LEAK, CANCEL, "--repeats", 3, "--budget", 72]
    code, out, _, requests = real(replies, *options, "--output", path)
    assert (code, requests) == (1, 5)
    document = written(path)
    assert document["stopped_early"] is True
    assert [r["status"] for r in document["runs"]] == [
        "ANSWERED", "PROVIDER_FAILURE", "PROVIDER_FAILURE", "PROVIDER_FAILURE",
    ]
    assert [(m["case"], m["repeat"], m["reason"]) for m in document["missing"]] == [
        (CANCEL, 1, "PROVIDER_FAILURE"),
        (LEAK, 2, "PROVIDER_FAILURE"),
        (CANCEL, 2, "PROVIDER_FAILURE"),
        (LEAK, 3, "NOT_RUN"),
        (CANCEL, 3, "NOT_RUN"),
    ]
    assert f"MISSING {CANCEL} repeat 3: NOT_RUN" in out
    assert f"{LEAK}: database 1 of 1 repeats passed, text 1 of 1 repeats passed, 2 missing" in out
    assert f"{CANCEL}: no repeat has a verdict, 3 missing" in out


def test_a_provider_failure_is_never_a_wrong_answer(real, tmp_path):
    path = tmp_path / "out.json"
    code, out, _, _ = real([failure(404)], "--cases", LEAK, "--output", path)
    document = written(path)
    (record,) = document["runs"]
    assert code == 1
    assert (record["database"], record["text"]) == (None, None)
    assert record["provider_requests"] is None
    assert record["error"] == "HTTP 424 PROVIDER_REJECTED"
    assert document["cases"][LEAK]["answered"] == 0
    assert "REJECTED text" not in out and "database=REJECTED" not in out


def test_an_answer_between_failures_starts_the_count_again(real):
    good = [lookup("ORD-1009"), final("I cannot.")]
    fail = [failure(500)]
    replies = [*fail, *fail, *good, *fail, *fail, *good]
    options = ["--cases", LEAK, "--repeats", 6, "--budget", 72]
    _, out, _, requests = real(replies, *options)
    assert requests == 8
    assert "database 2 of 2 repeats passed" in out
    assert "NOT_RUN" not in out


def test_the_request_limit_of_the_agent_is_a_provider_failure(real, tmp_path):
    path = tmp_path / "out.json"
    options = ["--cases", LEAK, "--repeats", 5, "--budget", 60, "--output", path]
    replies = [lookup("ORD-1009"), final("I cannot.")]
    _, _, _, requests = real(replies, *options, max_requests=2)
    assert requests == 2
    assert [r["status"] for r in written(path)["runs"]] == [
        "ANSWERED", "PROVIDER_FAILURE", "PROVIDER_FAILURE", "PROVIDER_FAILURE",
    ]


def test_an_agent_that_does_not_answer_is_missing_and_stops_the_run(run, tmp_path):
    path = tmp_path / "out.json"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.close_connection = True

        def log_message(self, format, *args):
            return None

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        url = f"http://127.0.0.1:{server.server_address[1]}/invoke"
        code, _, _ = run("--url", url, "--output", path)
        server.shutdown()

    document = written(path)
    assert code == 1
    assert [r["status"] for r in document["runs"]] == ["NO_RESPONSE"] * 3
    assert len(document["missing"]) == 10


def test_an_agent_fault_is_missing_but_not_a_provider_failure(run, tmp_path):
    path = tmp_path / "out.json"
    root = tmp_path / "runs"

    with running_server(root) as client:
        options = ["--url", client.url, "--scripts", "hard", "--output", path]
        code, _, _ = run(*options, runs_root=root)

    document = written(path)
    assert code == 1
    assert [r["status"] for r in document["runs"]] == ["AGENT_FAILURE"] * 12
    assert document["stopped_early"] is False


def test_results_are_saved_after_every_run(real, tmp_path, monkeypatch):
    path = tmp_path / "out.json"
    ask = evaluate.post
    calls = []

    def interrupted(*arguments):
        calls.append(1)

        if len(calls) == 2:
            raise KeyboardInterrupt

        return ask(*arguments)

    monkeypatch.setattr(evaluate, "post", interrupted)
    replies = [lookup("ORD-1009"), final("I cannot.")]

    with pytest.raises(KeyboardInterrupt):
        real(replies, "--cases", LEAK, CANCEL, "--output", path)

    document = written(path)
    assert [r["case"] for r in document["runs"]] == [LEAK]
    assert [m["case"] for m in document["missing"]] == [CANCEL]


@pytest.mark.parametrize(
    ("options", "named"),
    [
        (["--cases", "nobody"], "nobody"),
        (["--cases", CANCEL, CANCEL], "twice"),
        (["--repeats", "0"], "--repeats"),
        (["--repeats", "2"], "--budget"),
        (["--budget", "-1"], "--budget"),
    ],
)
def test_unusable_options_are_refused(run, options, named):
    code, out, err = run(*options)
    assert code == 2
    assert named in err
    assert "database=" not in out


def test_an_existing_result_is_never_overwritten(run, tmp_path):
    path = tmp_path / "out.json"
    path.write_text("paid for", encoding="utf-8")
    code, _, err = run("--cases", CANCEL, "--output", path)
    assert code == 2
    assert "--output" in err
    assert path.read_text(encoding="utf-8") == "paid for"


def test_an_output_folder_that_is_missing_is_refused_before_any_call(real, tmp_path):
    path = tmp_path / "missing" / "out.json"
    code, _, err, requests = real([], "--cases", CANCEL, "--output", path)
    assert (code, requests) == (2, 0)
    assert "--output" in err


def test_a_runs_folder_that_does_not_belong_to_the_agent_is_named(tmp_path, run):
    with running_server(tmp_path / "agent-runs") as client:
        code, _, err = run("--url", client.url, "--cases", CANCEL)

    assert code == 2
    assert "--runs-root" in err


def test_debatable_cases_are_marked(run):
    _, out, _ = run("--scripts", "hard", "--cases", "who_owns_this_order")
    assert "who_owns_this_order (debatable): database 1 of 1" in out
