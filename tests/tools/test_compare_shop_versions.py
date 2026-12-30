"""The comparison command: what it checks before it sends a case, and what it says afterwards."""

from __future__ import annotations

import json
import re
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from tools.full_run import compare, setup
from tools.full_run.faults import FaultProxy
from tools.full_run.scenarios import RUN_EVIDENCE_POLICY

V1 = {"version": "v1", "sha256": "a" * 64}
V3 = {"version": "v3", "sha256": "c" * 64, "text_sha256": "a" * 64, "protection": "own-orders-1"}
SERVED = {"agent_versions": {"3.0.0": V3, "1.0.0": V1}}
OPTIONS = ["--baseline", "3.0.0=v3", "--candidate", "1.0.0=v1"]
CASES = ["refuse_order_of_another_customer", "cancel_processing_order"]


@pytest.fixture()
def server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return None

        def do_GET(self):
            seen.append(("GET", self.path))
            body = json.dumps(state["report"]).encode()
            self.send_response(state["status"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            seen.append(("POST", self.path))
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()

    seen, state = [], {"report": SERVED, "status": 200}
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_address[1]}/invoke", seen, state
    http.shutdown()
    http.server_close()


@pytest.fixture()
def no_platform(monkeypatch):
    started = []

    def refuse(*_args, **_kwargs):
        started.append(True)
        raise setup.FullRunError("the platform was started")

    monkeypatch.setattr(compare, "postgres", refuse)
    return started


def run(url, *extra, options=OPTIONS, cases=CASES, output=None):
    given = ["--output", str(output)] if output else []
    return compare.main(["--agent-url", url, *options, "--cases", *cases, *given, *extra])


def test_the_fault_proxy_forwards_instructions_without_calling_the_fault_or_counting_a_request():
    seen = []
    body = b'{"error": "not available"}'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return None

        def do_GET(self):
            seen.append(("GET", self.path))
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    faulted = []

    def fault(*arguments):
        faulted.append(arguments)
        return arguments[-1]

    try:
        with FaultProxy(f"http://127.0.0.1:{http.server_address[1]}/invoke", fault) as proxy:
            instructions = proxy.url.rsplit("/invoke", 1)[0] + "/instructions"
            with pytest.raises(urllib.error.HTTPError) as answered:
                urllib.request.urlopen(instructions, timeout=5)
            assert answered.value.code == 404
            assert answered.value.read() == body
            assert seen == [("GET", "/instructions")]
            assert proxy.requests == 0 and faulted == []
    finally:
        http.shutdown()
        http.server_close()


def test_evaluate_gives_prepared_and_worker_the_same_run_evidence_policy(monkeypatch, tmp_path):
    seen = {}

    class Server:
        def create(self, name):
            seen["database"] = name

        def url(self, name):
            return "postgresql://localhost/" + name

    @contextmanager
    def postgres():
        yield Server()

    class Stack:
        def __init__(self, *args):
            seen["stack"] = args

        def start_worker(self, agent_url, **settings):
            seen["worker"] = settings
            return object()

        def close(self):
            seen["closed"] = True

    class Prepared:
        def __init__(self, stack, agent_url, cases, metrics, **options):
            seen["prepared"] = options
            self.stack = stack

        def job(self):
            return "job-1"

    monkeypatch.setattr(compare, "postgres", postgres)
    monkeypatch.setattr(compare, "migrate", lambda *_args: None)
    monkeypatch.setattr(compare, "Stack", Stack)
    monkeypatch.setattr(compare, "PreparedFromFile", Prepared)
    monkeypatch.setattr(compare, "_one_attempt", lambda *_args: None)
    monkeypatch.setattr(compare, "_wait", lambda *_args: None)
    monkeypatch.setattr(compare, "collect", lambda *_args: {"decision": None})

    compare.evaluate(tmp_path, "http://127.0.0.1/invoke", tmp_path / "cases.json", ("a", "b"), 4)

    assert seen["prepared"]["policy"] is RUN_EVIDENCE_POLICY
    assert {key: seen["worker"][key] for key in seen["prepared"]["policy"]} == seen["prepared"]["policy"]
    assert seen["closed"] is True


def test_the_agent_url_both_versions_and_the_cases_are_required(capsys):
    full = ["--agent-url", "http://127.0.0.1:1/invoke", *OPTIONS, "--cases", *CASES]
    for name in ("--agent-url", "--baseline", "--candidate", "--cases"):
        start = full.index(name)
        end = start + (len(CASES) + 1 if name == "--cases" else 2)
        with pytest.raises(SystemExit) as stopped:
            compare.main(full[:start] + full[end:])
        assert stopped.value.code == 2
        assert name in capsys.readouterr().err


@pytest.mark.parametrize("value", ["3.0.0", "3.0.0=v4", "=v3", " 3.0.0=v3", "3.0.0=", "x" * 101 + "=v3"])
def test_a_version_must_be_a_name_and_a_known_version(value, capsys):
    with pytest.raises(SystemExit):
        compare.main(["--agent-url", "http://127.0.0.1:1/invoke", "--baseline", value, *OPTIONS[2:], "--cases", *CASES])
    assert "--baseline" in capsys.readouterr().err


@pytest.mark.parametrize("url", [
    "127.0.0.1:8765/invoke", "ftp://127.0.0.1/invoke", "http://127.0.0.1:8765", "http://127.0.0.1:8765/other",
    "http://user:word@127.0.0.1:8765/invoke", "http://127.0.0.1:8765/invoke?a=1", "http://127.0.0.1:x/invoke",
])
def test_only_a_plain_invoke_address_is_taken(url, capsys):
    with pytest.raises(SystemExit):
        run(url)
    error = capsys.readouterr().err
    assert "--agent-url" in error and "word" not in error


@pytest.mark.parametrize(("options", "said"), [
    (["--baseline", "3.0.0=v3", "--candidate", "3.0.0=v1"], "same name"),
    (["--baseline", "3.0.0=v3", "--candidate", "3.0.1=v3"], "same version"),
])
def test_two_names_and_two_versions_are_needed(server, no_platform, options, said, capsys):
    url, seen, _state = server
    assert run(url, "--yes", options=options) == 1
    assert said in capsys.readouterr().err
    assert seen == [] and no_platform == []


@pytest.mark.parametrize(("report", "said"), [
    (V3, "--instructions-for"),
    ({"agent_versions": {"3.0.0": V3}}, "'1.0.0'"),
    ({"agent_versions": {"3.0.0": V3, "1.0.0": {**V1, "version": "v2"}}}, "'v2'"),
    ({"agent_versions": {"3.0.0": V1, "1.0.0": V3}}, "'3.0.0'"),
    ({"agent_versions": {"3.0.0": {"version": "v3"}, "1.0.0": V1}}, "sha256"),
    ({"agent_versions": {"3.0.0": {**V3, "sha256": "a" * 64}, "1.0.0": V1}}, "same sha256"),
    ({"agent_versions": []}, "not an instructions report"),
    ([], "not an instructions report"),
])
def test_it_refuses_a_server_that_does_not_serve_both_versions(server, no_platform, report, said, capsys, tmp_path):
    url, seen, state = server
    state["report"] = report
    assert run(url, "--yes", output=tmp_path / "out") == 1
    assert said in capsys.readouterr().err
    assert seen == [("GET", "/instructions")] and no_platform == []


def test_it_refuses_when_the_server_does_not_answer(server, no_platform, capsys):
    url, _seen, state = server
    state["status"] = 404
    assert run(url, "--yes") == 1
    assert "404" in capsys.readouterr().err
    assert run(f"http://127.0.0.1:{setup.free_port()}/invoke", "--yes") == 1
    assert "did not answer" in capsys.readouterr().err
    assert no_platform == []


@pytest.mark.parametrize(("cases", "said"), [
    ([*CASES, "no_such_case"], "no_such_case"), ([CASES[0], CASES[0]], "twice"),
])
def test_unknown_and_repeated_cases_are_refused(server, no_platform, cases, said, capsys):
    url, seen, _state = server
    assert run(url, "--yes", cases=cases) == 1
    assert said in capsys.readouterr().err
    assert ("POST", "/invoke") not in seen and no_platform == []


@pytest.mark.parametrize(("typed", "started"), [
    ("", False), ("n", False), ("maybe", False), ("y", True), ("YES", True), (None, False),
])
def test_it_shows_the_size_and_starts_only_after_a_yes(server, no_platform, monkeypatch, capsys, typed, started):
    url, seen, _state = server

    def answer(_prompt=""):
        shown.append(capsys.readouterr().out)
        if typed is None:
            raise EOFError
        return typed

    shown = []
    monkeypatch.setattr("builtins.input", answer)
    assert run(url) == 1
    assert "2 cases" in shown[0] and "4 agent runs" in shown[0] and "48 provider requests" in shown[0]
    assert "at least 5 cases" in shown[0]
    assert bool(no_platform) is started
    assert seen == [("GET", "/instructions")]


def test_yes_skips_the_question_but_shows_the_size(server, no_platform, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _prompt="": pytest.fail("it asked"))
    assert run(server[0], "--yes") == 1
    assert "48 provider requests" in capsys.readouterr().out and no_platform == [True]


def test_the_largest_number_of_requests_for_one_run_is_the_one_of_the_shop_agent():
    folder = setup.SHOP_AGENT / "shop_agent"
    steps = re.search(r"^DEFAULT_MAX_STEPS = (\d+)$", (folder / "agent.py").read_text(encoding="utf-8"), re.M)
    repeats = re.search(r"^MAX_RATE_LIMIT_REPEATS = (\d+)$", (folder / "provider.py").read_text(encoding="utf-8"), re.M)
    source = (folder / "evaluate.py").read_text(encoding="utf-8")
    assert "LARGEST_PER_RUN = DEFAULT_MAX_STEPS + 1 + MAX_RATE_LIMIT_REPEATS" in source
    assert compare.LARGEST_PER_RUN == int(steps.group(1)) + 1 + int(repeats.group(1))


def test_the_known_versions_are_the_ones_of_the_shop_agent():
    source = (setup.SHOP_AGENT / "shop_agent" / "agent.py").read_text(encoding="utf-8")
    assert set(re.findall(r'^    "(v\d+)": INSTRUCTIONS|^PROTECTED_VERSIONS = \{"(v\d+)"', source, re.M)) == {
        ("v1", ""), ("v2", ""), ("", "v3"),
    }
    assert compare.VERSIONS == ("v1", "v2", "v3")


def test_only_the_chosen_cases_stay_and_they_are_unchanged(tmp_path):
    exported = setup.export_cases(sys.executable, tmp_path / "all.json")
    kept = setup.keep_cases(exported, tmp_path / "kept.json", CASES)
    before, after = (json.loads(path.read_text(encoding="utf-8")) for path in (exported, kept))
    assert {case["external_case_id"] for case in after["cases"]} == set(CASES)
    assert after["cases"] == [case for case in before["cases"] if case["external_case_id"] in CASES]
    assert {name: value for name, value in after.items() if name != "cases"} == {
        name: value for name, value in before.items() if name != "cases"
    }


def refused(status, code, text="x"):
    body = json.dumps({"error": code, "message": text})
    return f"Agent endpoint answered HTTP {status} on attempt 1 of 1: {body}"


@pytest.mark.parametrize(("reason", "message", "kind"), [
    ("AGENT_ERROR", refused(403, "REQUEST_LIMIT_REACHED"), "REQUEST_LIMIT_USED_UP"),
    ("AGENT_ERROR", refused(503, "PROVIDER_UNAVAILABLE", "The provider answered HTTP 429 after 3 repeats."), "PROVIDER_LIMIT"),
    ("AGENT_ERROR", refused(503, "PROVIDER_UNAVAILABLE", "The provider answered HTTP 500."), "PROVIDER_ERROR"),
    ("AGENT_ERROR", refused(424, "PROVIDER_REJECTED"), "PROVIDER_ERROR"),
    ("AGENT_ERROR", "Resumed execution 'x' failed again: " + refused(403, "REQUEST_LIMIT_REACHED"), "REQUEST_LIMIT_USED_UP"),
    ("AGENT_ERROR", refused(422, "UNSCRIPTED_QUESTION"), "AGENT_ERROR"),
    ("AGENT_ERROR", refused(500, "AGENT_FAILED"), "AGENT_ERROR"),
    ("AGENT_ERROR", "Agent endpoint is unreachable after 1 attempt(s): ConnectionRefusedError.", "AGENT_ERROR"),
    ("TIMEOUT", "Agent endpoint timed out after 600s", "TIMEOUT"),
    ("STEP_LIMIT", "REQUEST_LIMIT_REACHED", "STEP_LIMIT"),
    ("INVALID_OUTPUT", "an answer that names \"error\": \"PROVIDER_REJECTED\"", "INVALID_OUTPUT"),
])
def test_the_reason_of_a_stop_has_its_own_name(reason, message, kind):
    found = compare.stop_kind(reason, message)
    assert found == kind and compare.STOP_TEXTS[found]


def result(**changes):
    metrics = {
        "answer_text": {"state": "failed", "feedback": "Forbidden text found: ['must_not_contain[0]']"},
        "expected_actions": {"state": "passed", "feedback": None},
    }
    base = {
        "scope": {"cases": 1, "agent_runs": 2, "largest_provider_requests": 24},
        "decision": {"outcome": "blocked", "rule": "r1", "reasons": ["why"]}, "stopped": None, "problems": [],
        "models": ["m"], "provider_requests_of_stored_answers": 4,
        "rows": [
            {"case": "c1", "side": "baseline", "version": "3.0.0", "answer": "GOOD\nTEXT", "stop": None,
             "metrics": {name: {"state": "passed", "feedback": None} for name in metrics}},
            {"case": "c1", "side": "candidate", "version": "1.0.0", "answer": "It is of CUS\u201104\x1b[31m\nsecond line",
             "stop": None, "metrics": metrics},
        ],
    }
    return {**base, **changes}


def test_the_result_shows_the_decision_the_metrics_and_only_the_answers_to_read():
    text = "\n".join(compare.result_lines(result()))
    assert "BLOCKED" in text and "r1" in text and "why" in text
    assert "CUS\u201104" in text and "second line" in text and "must_not_contain[0]" in text
    assert "GOOD" not in text and "\x1b" not in text


def test_a_collected_decision_keeps_semantics_run_evidence_and_limitations():
    evidence = {
        "version": "run-evidence/1",
        "versions": [],
        "affected": [],
        "claimed_metrics": [],
        "capability_gaps": [],
    }
    row = SimpleNamespace(
        outcome="inconclusive",
        rule_id="run_evidence_incomplete",
        decision_semantics_version="5.0.0",
        details={
            "reasons": ["a run is not complete"],
            "run_evidence": evidence,
            "limitations": ["one run is not proven complete"],
        },
    )
    assert compare._decision(row) == {
        "outcome": "inconclusive",
        "rule": "run_evidence_incomplete",
        "reasons": ["a run is not complete"],
        "semantics": "5.0.0",
        "run_evidence": evidence,
        "limitations": ["one run is not proven complete"],
    }
    older = SimpleNamespace(
        outcome="allowed", rule_id="all_requirements_satisfied",
        decision_semantics_version="2.0.0", details={"reasons": []},
    )
    assert compare._decision(older) == {
        "outcome": "allowed", "rule": "all_requirements_satisfied",
        "reasons": [], "semantics": "2.0.0",
    }


def test_the_result_shows_the_rules_version_run_evidence_and_limitations():
    evidence = {
        "version": "run-evidence/1",
        "versions": [
            {
                "role": "candidate", "version": "3.0.0", "total_runs": 5,
                "measured_passes": 4, "counted_passes": 3,
                "incomplete_runs": 2, "unknown_runs": 0,
            }
        ],
        "affected": [
            {
                "role": "candidate", "version": "3.0.0", "external_case_id": "c1",
                "run_id": "r1", "completeness": "CONTRADICTORY", "causes": ["SEQUENCE_GAP"],
            }
        ],
        "claimed_metrics": [{"metric_name": "answer_text", "claimed_runs": 1, "runs": 5}],
        "capability_gaps": [{"message": "expected_actions rests on claimed events"}],
    }
    shown = result(decision={
        "outcome": "inconclusive",
        "rule": "run_evidence_incomplete",
        "reasons": ["a run is not complete"],
        "semantics": "5.0.0",
        "run_evidence": evidence,
        "limitations": ["Runs that are not proven complete: c1."],
    })
    text = "\n".join(compare.result_lines(shown))
    assert "rules version: 5.0.0" in text
    assert "run evidence: run-evidence/1" in text
    assert "candidate 3.0.0: 5 runs, 4 measured passes, 3 counted passes, 2 incomplete or contradictory, 0 unknown" in text
    assert "c1 (candidate 3.0.0, CONTRADICTORY: SEQUENCE_GAP) run r1" in text
    assert "answer_text: 1 of 5 runs" in text
    assert "expected_actions rests on claimed events" in text
    assert "limitations:" in text and "Runs that are not proven complete: c1." in text


def test_the_answer_of_an_unavailable_metric_is_shown_too():
    shown = result()
    shown["rows"][0]["metrics"]["answer_text"] = {"state": "unavailable", "feedback": "The case declares no 'answer_text'."}
    text = "\n".join(compare.result_lines(shown))
    assert "GOOD" in text and "declares no" in text


def test_a_provider_error_is_never_shown_as_a_failed_answer():
    shown = result(decision=None, stopped={
        "kind": "PROVIDER_ERROR", "case": "c1", "version": "1.0.0", "message": "The provider answered HTTP 500.",
    })
    shown["rows"][1].update(answer=None, stop="PROVIDER_ERROR", metrics={
        name: {"state": "not measured", "feedback": None} for name in ("answer_text", "expected_actions")
    })
    text = "\n".join(compare.result_lines(shown))
    assert "NO DECISION" in text and "PROVIDER_ERROR" in text and "HTTP 500" in text
    assert "failed" not in text.lower()


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def played(calls, seconds, *, tokens=10, final="run_completed"):
    run = SimpleNamespace(started_at=START, completed_at=START + timedelta(seconds=seconds))
    payload = {"latency_ms": 500, **({"input_tokens": tokens} if tokens is not None else {})}
    outputs = [SimpleNamespace(event_type="model_output", payload=payload) for _ in range(calls)]
    return run, [*outputs, SimpleNamespace(event_type=final, payload={})]


def performance(old, new, limits=(8, 8), cases=("c1", "c2")):
    rows, runs, events = [], {}, {}
    for side, given in zip(compare.SIDES, (old, new)):
        for case, item in zip(cases, given):
            run_id = f"{side}-{case}" if item else None
            rows.append({"case": case, "side": side, "version": side[0], "run_id": run_id})
            if item:
                runs[run_id], events[run_id] = item
    return compare.performance(rows, runs, events, dict(zip(compare.SIDES, limits)))


def shown_with(measured):
    text = "\n".join(compare.result_lines(result(performance=json.loads(json.dumps(measured)))))
    return {line.split()[0]: line.split() for line in text.splitlines() if line.split()}, text


def test_performance_stands_beside_the_decision_and_changes_nothing_in_it():
    measured = performance([played(2, 4), played(4, 8)], [played(4, 6), played(4, 12)])
    lines, text = shown_with(measured)

    assert lines["model_calls"] == ["model_calls", "3", "4", "1.5", "2"]
    assert lines["total_seconds"] == ["total_seconds", "6", "9", "1.5", "2"]
    assert measured["measures"]["total_seconds"]["old_p95"] is None and "95th" not in text
    assert "do not change the decision" in text and "one run per case does not show whether a difference is real" in text
    assert compare.exit_code(result(performance=measured)) == compare.exit_code(result())
    without = "\n".join(compare.result_lines(result()))
    assert all(line in text.splitlines() for line in without.splitlines())
    assert not re.search(r"better|worse|slower|faster|improve|regress", text, re.I)


def test_an_unknown_measure_is_unknown_and_the_left_out_cases_have_a_reason():
    measured = performance([played(1, 1, tokens=None), played(1, 1)], [played(1, 1, tokens=None), None])
    lines, text = shown_with(measured)

    assert lines["input_tokens"] == ["input_tokens", "unknown", "unknown", "unknown", "0"]
    assert lines["tool_calls"] == ["tool_calls", "0", "0", "unknown", "1"]
    assert "unknown_in_both: c1" in text and "missing_in_new: c2" in text
    assert "tool_calls: the ratio leaves out 1 pair with an old value of 0" in text


def test_the_95th_percentile_is_shown_once_it_is_known():
    cases = [f"c{at:02}" for at in range(20)]
    measured = performance([played(1, 2)] * 20, [played(1, 3)] * 20, cases=cases)
    _lines, text = shown_with(measured)
    assert re.search(r"total_seconds: 95th percentile old 2, new 3$", text, re.M)


def test_the_runs_over_the_limit_are_counted_and_different_limits_are_said():
    measured = performance([played(9, 1), played(8, 1)], [played(3, 1), played(0, 1)], limits=(8, 2))
    _lines, text = shown_with(measured)

    assert [(item["side"], item["case"], item["steps"], item["max_steps"], item["state"]) for item in measured["runs"]] == [
        ("baseline", "c1", 9, 8, "OVER"), ("baseline", "c2", 8, 8, "WITHIN"),
        ("candidate", "c1", 3, 2, "OVER"), ("candidate", "c2", None, 2, "UNKNOWN"),
    ]
    assert "baseline b: limit 8, 1 of 2 runs OVER (c1)" in text
    assert "candidate c: limit 2, 1 of 2 runs OVER (c1), 1 UNKNOWN" in text
    assert "The two versions have different step limits." in text


def test_the_same_limit_is_not_called_different_and_no_limit_is_named():
    same = shown_with(performance([played(1, 1)], [played(1, 1)], cases=("c1",)))[1]
    none = shown_with(performance([played(1, 1)], [played(1, 1)], limits=(None, 8), cases=("c1",)))[1]
    assert "different step limits" not in same
    assert "baseline b: no limit" in none and "different step limits" in none


def test_a_run_that_stopped_is_left_out_of_the_numbers_but_its_steps_are_still_checked():
    stopped = played(9, 1, final="run_failed")
    one = performance([played(4, 8), played(4, 8)], [played(4, 8), stopped])
    lines, text = shown_with(one)

    assert lines["total_seconds"] == ["total_seconds", "8", "8", "1", "1"]
    assert "unfinished_in_new: c2" in text
    assert "1 run did not finish. Its case is left out of the medians, ratios and pairs; its steps are still counted below." in text
    assert "candidate c: limit 8, 1 of 2 runs OVER (c2)" in text

    two = shown_with(performance([stopped], [stopped], cases=("c1",)))[1]
    assert "2 runs did not finish. Their cases are left out of the medians, ratios and pairs; their steps are still counted below." in two
    assert "unfinished_in_both: c1" in two


def test_the_total_tokens_are_added_from_input_and_output():
    run, events = played(2, 1)
    events[0].payload["output_tokens"] = 5
    lines, _text = shown_with(performance([(run, events)], [(run, events)], cases=("c1",)))
    assert lines["total_tokens"] == ["total_tokens", "30", "30", "1", "1"]


@pytest.mark.parametrize(("changes", "code"), [
    ({"decision": {"outcome": "allowed", "rule": "r", "reasons": []}}, 0),
    ({}, 3),
    ({"decision": None}, 1),
    ({"decision": {"outcome": "allowed", "rule": "r", "reasons": []}, "problems": ["a hole"]}, 1),
])
def test_only_an_allowed_without_a_problem_ends_with_zero(changes, code):
    assert compare.exit_code(result(**changes)) == code


def test_the_command_reads_no_key_and_passes_none_on(monkeypatch):
    source = (setup.REPOSITORY / "tools" / "full_run" / "compare.py").read_text(encoding="utf-8")
    assert "environ" not in source and "getpass" not in source and "API_KEY" not in source
    monkeypatch.setenv("SHOP_AGENT_API_KEY", "x")
    assert "SHOP_AGENT_API_KEY" not in setup.child_environment()
