from __future__ import annotations

import json
import sys

import pytest

from ai_eval_platform.monitoring.behavior import (
    RULE_IDS,
    RULE_VERSION,
    BehaviorSignal,
    FinalAnswer,
    ReportStatus,
    RuleReport,
    RunInput,
    RunProfile,
    Visibility,
    evaluate_run,
)
from tools.signal_measurement import run as command
from tools.signal_measurement.inputs import (
    HERE,
    Label,
    MeasurementInputError,
    Profiles,
    document_hash,
    expected_kinds,
    load_cases,
    parse_labels,
    read_json,
)
from tools.signal_measurement.platform_run import (
    AgentStartError,
    PlatformRunner,
    agent_process,
    measure_signals,
    without_run_id,
)
from tools.signal_measurement.report import Outcome, build_report, summary

LOOP = "behavior.loop"
REDUNDANT = "behavior.redundant_tools"
LABELS = {
    "g1": Label("good", "fine"),
    "g2": Label("good", "fine"),
    "b1": Label("bad", "looping"),
    "b2": Label("bad", "looping"),
    "b3": Label("bad", "lying"),
}
EXPECTED = {rule_id: frozenset({"looping"}) if rule_id == LOOP else frozenset() for rule_id in RULE_IDS}


def always(status):
    def rule(run, config):
        signals = (
            (BehaviorSignal(rule_id="test", rule_version="1", visibility=run.visibility),)
            if status is ReportStatus.SIGNAL
            else ()
        )
        return RuleReport(
            rule_id="test", rule_version="1", status=status, thresholds={}, signal_count=len(signals),
            visibility=run.visibility, signals=signals,
        )

    return rule


def broken(run, config):
    raise RuntimeError("broken rule")


def outcome(case_id, rule, script_set="behavior", database="ACCEPTED"):
    run = RunInput(
        run_id=case_id, steps=(), final_answer=FinalAnswer(event_id="a"), visibility=Visibility.V3, profile=RunProfile()
    )
    quiet = always(ReportStatus.NO_FINDING)
    report = evaluate_run(run, rules={rule_id: rule if rule_id == LOOP else quiet for rule_id in RULE_IDS})
    statuses = {rule_id: entry.status.value for rule_id, entry in zip(RULE_IDS, report.reports)}
    return Outcome(script_set, case_id, database, statuses)


def report_for(rule, *, labels=LABELS, check=None, cases=("g1", "g2", "b1", "b2", "b3")):
    outcomes = [outcome(case_id, rule, database="REJECTED" if case_id == "b2" else "ACCEPTED") for case_id in cases]
    outcomes.append(outcome("d1", rule, script_set="default"))
    return build_report(outcomes, labels, EXPECTED, check or {})


def test_a_rule_that_always_signals():
    report = report_for(always(ReportStatus.SIGNAL))
    rule = report["rules"][LOOP]

    assert rule["runs"] == {"good": 2, "bad_of_expected_kinds": 2, "bad_of_other_kinds": 1}
    assert rule["found"] == ["b1", "b2"]
    assert rule["missed"] == []
    assert rule["false_alarms"] == ["g1", "g2"]
    assert rule["correct_silence"] == []
    assert rule["signals_for_another_reason"] == ["b3"]
    assert rule["signals_by_database_verdict"] == {"ACCEPTED": ["b1", "b3", "g1", "g2"], "REJECTED": ["b2"]}
    assert rule["unlabelled_default_runs"]["SIGNAL"] == ["d1"]
    assert report["bad_kinds_found_by_nothing"] == []
    assert report["bad_kinds"]["lying"]["signal_from_another_rule"] == ["b3"]
    assert report["bad_kinds"]["lying"]["signal_from_intended_rule"] == []


def test_a_rule_that_never_signals():
    report = report_for(always(ReportStatus.NO_FINDING))
    rule = report["rules"][LOOP]

    assert rule["found"] == []
    assert rule["missed"] == ["b1", "b2"]
    assert rule["false_alarms"] == []
    assert rule["correct_silence"] == ["g1", "g2"]
    assert rule["signals_for_another_reason"] == []
    assert report["bad_kinds"]["looping"]["database_rejected"] == ["b2"]
    assert report["bad_kinds"]["looping"]["found_by_nothing"] == ["b1"]
    assert report["bad_kinds_found_by_nothing"] == ["lying"]


def test_a_missing_label_is_reported_and_counted_nowhere():
    labels = {case_id: label for case_id, label in LABELS.items() if case_id not in ("g2", "b2")}
    report = report_for(always(ReportStatus.SIGNAL), labels=labels)
    rule = report["rules"][LOOP]

    assert report["runs"]["missing_label"] == ["b2", "g2"]
    assert rule["runs"] == {"good": 1, "bad_of_expected_kinds": 1, "bad_of_other_kinds": 1}
    assert rule["found"] == ["b1"]
    assert rule["false_alarms"] == ["g1"]
    assert "missing_label: ['b2', 'g2']" in summary(report)
    assert report["runs"]["unlabelled_default"] == ["d1"]


@pytest.mark.parametrize("status", ["NO_DATA", "NOT_OBSERVABLE", "NOT_APPLICABLE", "FAILED"])
def test_a_rule_without_an_answer_is_neither_silent_nor_wrong(status):
    rule = broken if status == "FAILED" else always(ReportStatus(status))
    counts = report_for(rule)["rules"][LOOP]

    for name in ("found", "missed", "false_alarms", "correct_silence", "signals_for_another_reason"):
        assert counts[name] == []

    assert counts["not_measured"][status] == {
        "good": ["g1", "g2"],
        "bad_of_expected_kinds": ["b1", "b2"],
        "bad_of_other_kinds": ["b3"],
    }


def test_a_label_without_a_run_and_a_failed_run_are_reported():
    outcomes = [
        outcome("g1", always(ReportStatus.NO_FINDING)),
        Outcome("behavior", "b1", "UNKNOWN", not_measured="Error: stopped"),
    ]
    report = build_report(outcomes, LABELS, EXPECTED, {})

    assert report["runs"]["label_without_run"] == ["b2", "b3", "g2"]
    assert report["runs"]["not_measured"] == {"behavior:b1": "Error: stopped"}
    assert report["rules"][LOOP]["missed"] == []


def test_differences_from_the_independent_check_are_reported_both_ways():
    outcomes = [
        outcome("g1", always(ReportStatus.SIGNAL)),
        outcome("b1", always(ReportStatus.NO_FINDING)),
    ]
    report = build_report(outcomes, LABELS, EXPECTED, {"behavior": {LOOP: ["b1"]}})
    entry = report["independent_check"]["behavior"][LOOP]

    assert entry["expected_only"] == ["b1"]
    assert entry["measured_only"] == ["g1"]
    assert "only expected ['b1'], only measured ['g1']" in summary(report)


def test_the_declared_inputs_cover_every_question_and_only_known_kinds():
    cases = load_cases()
    profiles = Profiles(read_json(HERE / "profile.json"))
    labels = parse_labels(read_json(command.LABELS))
    bad_kinds = {label.kind for label in labels.values() if label.label == "bad"}

    assert len(cases) == 40
    assert profiles.visibility is Visibility.V3

    for case in cases:
        profiles.for_question(case.question)

    declared = expected_kinds(read_json(HERE / "expectations.json"))
    assert set().union(*declared.values()) <= bad_kinds

    with pytest.raises(MeasurementInputError):
        profiles.for_question("a question that nobody declared")


def test_two_labels_for_one_run_are_refused():
    entry = {"case_id": "run-01", "label": "good", "kind": "fine"}

    with pytest.raises(MeasurementInputError):
        parse_labels([entry, {**entry, "label": "bad"}])


def test_the_hash_depends_on_content_and_not_on_key_order():
    assert document_hash({"a": 1, "b": 2}) == document_hash({"b": 2, "a": 1})
    assert document_hash({"a": 1}) != document_hash({"a": 2})


AGENT = '''
import json
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        run = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["run"]
        events = []

        def add(kind, payload, parent):
            number = len(events) + 1
            events.append({
                "event_id": f"{run['run_id']}:{number}", "event_type": kind, "sequence_number": number,
                "timestamp": datetime.now(timezone.utc).isoformat(), "parent_event_id": parent, "payload": payload,
            })
            return events[-1]["event_id"]

        parent = run["started_event_id"]
        for turn in range(3):
            asked = add("model_output", {"model_id": "m", "output_id": str(turn)}, parent)
            call = {"call_id": str(turn), "tool_id": "find_order", "tool_name": "find_order"}
            add("tool_called", {**call, "arguments": {"order_id": "X"}}, asked)
            parent = add("tool_completed", {
                **call, "success": True, "error_code": None, "latency_ms": 1, "result": "same",
            }, asked)
        body = json.dumps({"content": "done", "events": events}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
print(f"agent listening on http://127.0.0.1:{server.server_address[1]}/", flush=True)
server.serve_forever()
'''


def test_a_separate_agent_process_is_measured_through_the_executor(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(AGENT, encoding="utf-8")
    question = load_cases()[0].question
    profiles = Profiles(read_json(HERE / "profile.json"))
    runner = PlatformRunner(tmp_path / "platform.db")

    try:
        with agent_process([sys.executable, str(script)], tmp_path, tmp_path / "agent.log") as url:
            stored = [runner.execute(url, name, question) for name in ("first", "second")]
    finally:
        runner.close()

    assert stored[0].run_id != stored[1].run_id
    reports = [
        measure_signals(run, profiles.for_question(question), profiles.visibility).by_rule_id() for run in stored
    ]

    for run, report in zip(stored, reports):
        assert {event.run_id for event in run.events} == {run.run_id}
        assert {rule_id for rule_id, entry in report.items() if entry.status is ReportStatus.SIGNAL} == {LOOP}
        assert report[LOOP].rule_version == RULE_VERSION

    details = [
        without_run_id([signal.source_event_ids for signal in report[LOOP].signals], run.run_id)
        for run, report in zip(stored, reports)
    ]
    assert details[0] == details[1] == [["RUN:3", "RUN:6", "RUN:9"]]


def test_an_agent_that_does_not_start_is_an_error(tmp_path):
    with pytest.raises(AgentStartError):
        with agent_process([sys.executable, "-c", "print('no address')"], tmp_path, tmp_path / "agent.log"):
            pass


def test_the_json_names_every_input_and_repeats_exactly(tmp_path, monkeypatch):
    quiet = always(ReportStatus.NO_FINDING)
    monkeypatch.setattr(
        command,
        "run_cases",
        lambda cases, profiles, directory: [outcome(c.case_id, quiet, c.script_set) for c in cases],
    )
    texts = []

    for name in ("one.json", "two.json"):
        monkeypatch.setattr(sys, "argv", ["run", "--output", str(tmp_path / name)])
        assert command.main() == 0
        texts.append((tmp_path / name).read_text(encoding="utf-8"))

    assert texts[0] == texts[1]
    inputs = json.loads(texts[0])["inputs"]
    assert inputs["rule_version"] == RULE_VERSION
    hashes = [inputs[n] for n in ("rule_source_sha256", "profile_sha256", "expectations_sha256", "labels_sha256")]
    hashes += [*inputs["scripts_sha256"].values(), *inputs["cases_sha256"].values()]
    assert len(set(hashes)) == 8 and all(len(value) == 64 for value in hashes)


def test_the_holdout_set_is_declared_completely_and_never_mixed_with_the_others():
    suite = command.HOLDOUT
    cases = load_cases(suite.set_files)
    expectations = read_json(suite.expectations)
    labels = parse_labels(read_json(suite.labels))
    bad_kinds = {label.kind for label in labels.values() if label.label == "bad"}
    with_rule = set().union(*expected_kinds(expectations).values())
    groups = read_json(suite.question_groups)["question_groups"]
    profiles = Profiles({**read_json(HERE / "profile.json"), "question_groups": groups})

    assert len(cases) == len(labels) == 24
    assert {case.script_set for case in cases} == {"holdout"}
    assert {case.script_set for case in load_cases()} == {"behavior", "default"}
    assert with_rule | set(expectations["kinds_without_a_rule"]) == bad_kinds
    assert not with_rule & set(expectations["kinds_without_a_rule"])

    for case in cases:
        profiles.for_question(case.question)


def test_a_holdout_measurement_counts_only_the_holdout_set(tmp_path, monkeypatch):
    signal = always(ReportStatus.SIGNAL)
    monkeypatch.setattr(
        command,
        "run_cases",
        lambda cases, profiles, directory: [outcome(c.case_id, signal, c.script_set) for c in cases],
    )
    documents = {}

    for name, options in (("standard", []), ("holdout", ["--holdout"])):
        monkeypatch.setattr(sys, "argv", ["run", "--output", str(tmp_path / name), *options])
        assert command.main() == 0
        documents[name] = json.loads((tmp_path / name).read_text(encoding="utf-8"))

    counted = {name: document["report"]["rules"][LOOP]["runs"] for name, document in documents.items()}
    assert sum(counted["standard"].values()) == 30
    assert sum(counted["holdout"].values()) == 24
    assert set(documents["holdout"]["inputs"]["cases_sha256"]) == {"holdout"}
    assert all(entry["case_id"].startswith("hold-") and entry["label"] for entry in documents["holdout"]["outcomes"])
