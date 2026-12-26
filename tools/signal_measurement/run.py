from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ai_eval_platform.monitoring.behavior import RULE_VERSION, RuleConfig

from .inputs import (
    HERE,
    LABELLED_SET,
    SET_FILES,
    SHOP_AGENT,
    Case,
    MeasurementInputError,
    Profiles,
    document_hash,
    expected_kinds,
    load_cases,
    parse_labels,
    read_json,
    rule_source_hash,
)
from .platform_run import PlatformRunner, agent_process, measure_signals, without_run_id
from .report import Outcome, build_report, summary

FORMAT_VERSION = 1
LABELS = SHOP_AGENT / "behavior" / "labels.json"
VERDICTS = {0: "ACCEPTED", 1: "REJECTED"}


def agent_python() -> Path:
    for candidate in (SHOP_AGENT / ".venv" / "Scripts" / "python.exe", SHOP_AGENT / ".venv" / "bin" / "python"):
        if candidate.is_file():
            return candidate

    raise MeasurementInputError("The shop agent has no virtual environment; see docs/reports/shop_agent.md.")


def database_verdict(python: Path, case: Case, run_id: str, runs_root: Path) -> str:
    result = subprocess.run(
        [
            str(python), "-m", "shop_agent.checker", "--scripts", case.script_set, "--case", case.case_id,
            "--run-id", run_id, "--runs-root", str(runs_root),
        ],
        cwd=SHOP_AGENT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    verdict = VERDICTS.get(result.returncode)
    lines = result.stdout.split()

    if verdict is None or not lines or lines[-1] != verdict:
        raise RuntimeError(f"The database checker failed for {case.script_set}:{case.case_id}: {result.stderr[-500:]}")

    return verdict


def run_cases(cases: list[Case], profiles: Profiles, directory: Path) -> list[Outcome]:
    python = agent_python()
    runner = PlatformRunner(directory / "platform.db")
    pending: list[tuple[Case, Path, str, dict[str, str], dict[str, Any]]] = []
    outcomes: list[Outcome] = []

    try:
        for script_set in SET_FILES:
            runs_root = directory / f"runs-{script_set}"
            command = [
                str(python), "-m", "shop_agent.server", "--port", "0", "--scripts", script_set,
                "--runs-root", str(runs_root),
            ]

            with agent_process(command, SHOP_AGENT, directory / f"agent-{script_set}.log") as url:
                for case in (item for item in cases if item.script_set == script_set):
                    try:
                        stored = runner.execute(url, f"{script_set}-{case.case_id}", case.question)
                        report = measure_signals(stored, profiles.for_question(case.question), profiles.visibility)
                    except Exception as error:
                        reason = f"{type(error).__name__}: {error}"
                        outcomes.append(Outcome(script_set, case.case_id, "UNKNOWN", not_measured=reason))
                        continue

                    statuses = {entry.rule_id: entry.status.value for entry in report.reports}
                    signals = {
                        entry.rule_id: without_run_id([signal.details for signal in entry.signals], stored.run_id)
                        for entry in report.reports
                        if entry.signals
                    }
                    pending.append((case, runs_root, stored.run_id, statuses, signals))
    finally:
        runner.close()

    with ThreadPoolExecutor(4) as pool:
        verdicts = pool.map(lambda item: database_verdict(python, item[0], item[2], item[1]), pending)

        for (case, _root, _run_id, statuses, signals), verdict in zip(pending, verdicts):
            outcomes.append(Outcome(case.script_set, case.case_id, verdict, statuses, signals))

    return sorted(outcomes, key=lambda item: (item.script_set, item.case_id))


def measure() -> dict[str, Any]:
    cases = load_cases()
    labels_document = read_json(LABELS)
    profile_document = read_json(HERE / "profile.json")
    expectations = read_json(HERE / "expectations.json")
    independent_check = read_json(HERE / "independent_check.json")
    labels = parse_labels(labels_document)
    expected = expected_kinds(expectations)
    profiles = Profiles(profile_document)

    for case in cases:
        profiles.for_question(case.question)

    with tempfile.TemporaryDirectory(prefix="signal-measurement-", ignore_cleanup_errors=True) as directory:
        outcomes = run_cases(cases, profiles, Path(directory))

    return {
        "format_version": FORMAT_VERSION,
        "inputs": {
            "rule_version": RULE_VERSION,
            "rule_source_sha256": rule_source_hash(),
            "rule_config": RuleConfig().model_dump(mode="json"),
            "profile_sha256": document_hash(profile_document),
            "expectations_sha256": document_hash(expectations),
            "labels_sha256": document_hash(labels_document),
            "scripts_sha256": {name: document_hash(read_json(files[0])) for name, files in SET_FILES.items()},
            "cases_sha256": {name: document_hash(read_json(files[1])) for name, files in SET_FILES.items()},
        },
        "limits": [
            "These are counts of scripted runs. They are not error rates for real agents.",
            "The labels were written by the same session as the scripts and need the owner's review.",
        ],
        "report": build_report(outcomes, labels, expected, independent_check),
        "outcomes": [
            {
                "script_set": outcome.script_set,
                "case_id": outcome.case_id,
                "label": labels[outcome.case_id].label
                if outcome.script_set == LABELLED_SET and outcome.case_id in labels
                else None,
                "database": outcome.database,
                "statuses": dict(outcome.statuses),
                "signals": dict(outcome.signals),
                "not_measured": outcome.not_measured,
            }
            for outcome in outcomes
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(prog="tools.signal_measurement.run")
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()

    try:
        document = measure()
    except MeasurementInputError as error:
        print(f"signal measurement: {error}", file=sys.stderr)
        return 2

    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(summary(document["report"]))
    runs = document["report"]["runs"]
    return 1 if runs["not_measured"] or runs["missing_label"] or runs["label_without_run"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
