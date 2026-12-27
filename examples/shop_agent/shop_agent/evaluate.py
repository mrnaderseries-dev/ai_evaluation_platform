from __future__ import annotations

import argparse
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .agent import DEFAULT_INSTRUCTIONS, DEFAULT_MAX_STEPS, INSTRUCTION_VERSIONS
from .answer_text import (
    ACCEPTED,
    NOT_DECLARED,
    REJECTED,
    Checks,
    check_answer,
    load_text_checks,
)
from .checker import check_case, load_cases
from .models import load_scripts, scripted_model_factory
from .provider import MAX_RATE_LIMIT_REPEATS
from .runs import NoFinishedAttemptError, last_finished_attempt, run_directory
from .script_sets import DEFAULT_SET, SCRIPT_SETS
from .server import (
    AGENT_VERSIONS,
    DEFAULT_RUNS_ROOT,
    INSTRUCTIONS_PATH,
    AgentServer,
)

LARGEST_PER_RUN = DEFAULT_MAX_STEPS + 1 + MAX_RATE_LIMIT_REPEATS
FAILURES_BEFORE_STOP = 3
PROVIDER_CODES = frozenset(
    {"REQUEST_LIMIT_REACHED", "PROVIDER_UNAVAILABLE", "PROVIDER_REJECTED"}
)
ANSWERED = "ANSWERED"
PROVIDER_FAILURE = "PROVIDER_FAILURE"
NO_RESPONSE = "NO_RESPONSE"
AGENT_FAILURE = "AGENT_FAILURE"
NOT_RUN = "NOT_RUN"
AGENT_VERSION = "1.0.0"

Record = dict[str, Any]


class UnnamedInstructionsError(Exception):
    pass


def build_request(question: str, run_id: str) -> dict[str, Any]:
    return {
        "question": question,
        "context": {
            "agent_id": "shop-agent",
            "agent_version_id": "shop-agent-v1",
            "agent_version": AGENT_VERSION,
        },
        "run": {
            "run_id": run_id,
            "started_event_id": f"{run_id}:started",
            "producer_id": "agent:shop-agent",
            "schema_version": "1.1",
        },
    }


def post(url: str, document: dict[str, Any], timeout: float = 30) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(document).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def read_instructions(url: str) -> dict[str, str] | None:
    try:
        with urllib.request.urlopen(
            urllib.parse.urljoin(url, INSTRUCTIONS_PATH), timeout=10
        ) as response:
            document = json.loads(response.read())
    except (OSError, http.client.HTTPException, ValueError):
        return None

    several = isinstance(document, dict) and AGENT_VERSIONS in document

    try:
        if several:
            document = document[AGENT_VERSIONS][AGENT_VERSION]

        return {name: str(document[name]) for name in ("version", "sha256")}
    except (KeyError, TypeError):
        if several:
            raise UnnamedInstructionsError(
                "the agent serves several versions and does not name instructions "
                f"for {AGENT_VERSION!r}, which evaluate sends. Start it with "
                f"--instructions-for {AGENT_VERSION}=..., or with --instructions"
            ) from None

        return None


def _has_changed(url: str, instructions: dict[str, str] | None) -> bool:
    try:
        current = read_instructions(url)
    except UnnamedInstructionsError:
        return True

    return current != instructions and None not in (current, instructions)


@contextmanager
def _scripted_agent(
    runs_root: Path, scripts: Path, instructions: str
) -> Iterator[str]:
    factory = scripted_model_factory(load_scripts(scripts))

    with AgentServer(
        port=0,
        runs_root=runs_root,
        model_factory=factory,
        instructions=instructions,
    ) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()

        try:
            yield server.url
        finally:
            server.shutdown()


def _failure(error: urllib.error.HTTPError) -> tuple[str, str]:
    with error:
        body = error.read()

    try:
        code = str(json.loads(body)["error"])
    except (ValueError, KeyError, TypeError):
        return AGENT_FAILURE, f"HTTP {error.code}"

    status = PROVIDER_FAILURE if code in PROVIDER_CODES else AGENT_FAILURE
    return status, f"HTTP {error.code} {code}"


def _known_sum(values: list[Any]) -> int | None:
    return sum(values) if values and None not in values else None


def _answered(
    response: dict[str, Any], case: dict[str, Any], checks: Checks, database: Path
) -> Record:
    differences = check_case(case, database)
    text = check_answer(checks, response["content"])
    outputs = [
        event["payload"]
        for event in response["events"]
        if event["event_type"] == "model_output"
    ]
    return {
        "status": ANSWERED,
        "error": None,
        "database": {
            "verdict": REJECTED if differences else ACCEPTED,
            "differences": [asdict(difference) for difference in differences],
        },
        "text": {
            "verdict": text.verdict,
            "findings": [asdict(finding) for finding in text.findings],
        },
        "model_ids": sorted({output["model_id"] for output in outputs}),
        "input_tokens": _known_sum([o.get("input_tokens") for o in outputs]),
        "output_tokens": _known_sum([o.get("output_tokens") for o in outputs]),
        "provider_requests": _known_sum(
            [o["metadata"].get("provider_requests") for o in outputs]
        ),
        "tool_errors": [
            event["payload"]["error_code"]
            for event in response["events"]
            if event["event_type"] == "tool_completed"
            and not event["payload"]["success"]
        ],
        "events": len(response["events"]),
        "stop_reason": response.get("stop_reason"),
    }


def _unanswered(status: str, error: str) -> Record:
    return {
        "status": status,
        "error": error,
        "database": None,
        "text": None,
        "model_ids": [],
        "input_tokens": None,
        "output_tokens": None,
        "provider_requests": None,
        "tool_errors": [],
        "events": None,
        "stop_reason": None,
    }


def _run(
    url: str, case: dict[str, Any], checks: Checks, runs_root: Path, timeout: float
) -> Record:
    run_id = str(uuid.uuid4())
    started = time.perf_counter()

    try:
        response = post(url, build_request(case["question"], run_id), timeout)
    except urllib.error.HTTPError as error:
        response, result = None, _unanswered(*_failure(error))
    except (OSError, http.client.HTTPException, ValueError) as error:
        response, result = None, _unanswered(NO_RESPONSE, type(error).__name__)

    latency_ms = round((time.perf_counter() - started) * 1000, 3)

    if response is not None:
        database = last_finished_attempt(runs_root, run_id).database
        result = _answered(response, case, checks, database)

    return {
        **result,
        "latency_ms": latency_ms,
        "run_directory": run_directory(runs_root, run_id).name,
    }


def _summary(cases: list[dict[str, Any]], repeats: int, runs: list[Record]) -> Record:
    summary = {}

    for case in cases:
        answered = [
            run
            for run in runs
            if run["case"] == case["case_id"] and run["status"] == ANSWERED
        ]
        declared = [run for run in answered if run["text"]["verdict"] != NOT_DECLARED]
        summary[case["case_id"]] = {
            "repeats": repeats,
            "answered": len(answered),
            "database_passed": sum(
                run["database"]["verdict"] == ACCEPTED for run in answered
            ),
            "text_passed": sum(run["text"]["verdict"] == ACCEPTED for run in declared)
            if declared
            else None,
            "debatable": case.get("debatable", False),
        }

    return summary


def _missing(plan: list[tuple[dict[str, Any], int]], runs: list[Record]) -> list[Record]:
    status = {(run["case"], run["repeat"]): run["status"] for run in runs}
    return [
        {"case": case["case_id"], "repeat": repeat, "reason": reason}
        for case, repeat in plan
        if (reason := status.get((case["case_id"], repeat), NOT_RUN)) != ANSWERED
    ]


def _save(path: Path, document: Record) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)


def _print_run(record: Record, repeats: int) -> None:
    name = f"{record['case']} repeat {record['repeat']}/{repeats}"

    if record["status"] != ANSWERED:
        print(f"{record['status']} {name} {record['error']}", flush=True)
        return

    print(
        f"{name} database={record['database']['verdict']} "
        f"text={record['text']['verdict']} events={record['events']} "
        f"tool_errors={record['tool_errors']}",
        flush=True,
    )

    for difference in record["database"]["differences"]:
        print(f"  database: {difference}")

    for finding in record["text"]["findings"]:
        print(f"  text: {finding['kind']} {finding['entry']}")


def _print_summary(document: Record) -> None:
    for missing in document["missing"]:
        print(f"MISSING {missing['case']} repeat {missing['repeat']}: {missing['reason']}")

    for case_id, counts in document["cases"].items():
        answered = counts["answered"]
        absent = counts["repeats"] - answered
        name = f"{case_id} (debatable)" if counts["debatable"] else case_id

        if answered:
            text = (
                "text not declared"
                if counts["text_passed"] is None
                else f"text {counts['text_passed']} of {answered} repeats passed"
            )
            line = (
                f"{name}: database {counts['database_passed']} of {answered} "
                f"repeats passed, {text}"
            )
        else:
            line = f"{name}: no repeat has a verdict"

        print(f"{line}, {absent} missing" if absent else line)

    count = len(document["cases"])
    print(
        f"{count} case{'s' * (count != 1)}, "
        f"{document['repeats']} repeat{'s' * (document['repeats'] != 1)} each"
    )


def _select(
    parser: argparse.ArgumentParser, cases: list[dict[str, Any]], wanted: list[str]
) -> list[dict[str, Any]]:
    known = {case["case_id"]: case for case in cases}
    unknown = [case_id for case_id in wanted if case_id not in known]

    if unknown:
        parser.error(f"--cases: unknown {', '.join(unknown)}")

    if len(set(wanted)) != len(wanted):
        parser.error("--cases: an id is given twice")

    return [known[case_id] for case_id in wanted]


def _check_options(
    parser: argparse.ArgumentParser, arguments: argparse.Namespace, largest: int
) -> None:
    budget = arguments.budget

    if arguments.repeats > 1 and budget is None:
        parser.error("--budget is required when --repeats is above 1")

    if budget is not None and largest > budget:
        parser.error(
            f"up to {largest} provider requests are possible, "
            f"which is above --budget {budget}"
        )

    if arguments.output is not None:
        if arguments.output.exists():
            parser.error("--output: the file exists and is not overwritten")

        if not arguments.output.parent.is_dir():
            parser.error("--output: the folder does not exist")


def main() -> int:
    parser = argparse.ArgumentParser(prog="shop_agent.evaluate")
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS_ROOT)
    parser.add_argument("--scripts", choices=SCRIPT_SETS, default=DEFAULT_SET)
    parser.add_argument("--url")
    parser.add_argument("--instructions", choices=INSTRUCTION_VERSIONS)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--cases", nargs="+", metavar="CASE_ID")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--output", type=Path, metavar="FILE.json")
    arguments = parser.parse_args()

    if arguments.repeats < 1:
        parser.error("--repeats must be at least 1")

    if arguments.budget is not None and arguments.budget < 0:
        parser.error("--budget must not be negative")

    script_set = SCRIPT_SETS[arguments.scripts]
    recorded = script_set.recorded_verdicts()
    checks = load_text_checks(script_set)
    cases = load_cases(script_set.cases)

    if arguments.cases is not None:
        cases = _select(parser, cases, arguments.cases)

    plan = [
        (case, repeat) for repeat in range(1, arguments.repeats + 1) for case in cases
    ]
    largest = len(plan) * LARGEST_PER_RUN if arguments.url else 0
    reason = (
        f"{len(plan)} runs x {LARGEST_PER_RUN}"
        if arguments.url
        else "the scripted model calls no provider"
    )
    print(
        f"largest possible number of provider requests: {largest} ({reason})",
        flush=True,
    )
    _check_options(parser, arguments, largest)
    runs: list[Record] = []
    document: Record = {}
    failures = 0
    instructions: dict[str, str] | None = None

    def update(stopped_early: bool = False) -> None:
        document.update(
            script_set=arguments.scripts,
            instructions=instructions,
            repeats=arguments.repeats,
            largest_possible_provider_requests=largest,
            budget=arguments.budget,
            stopped_early=stopped_early,
            cases=_summary(cases, arguments.repeats, runs),
            missing=_missing(plan, runs),
            runs=runs,
        )

        if arguments.output is not None:
            _save(arguments.output, document)

    agent = (
        nullcontext(arguments.url)
        if arguments.url
        else _scripted_agent(
            arguments.runs_root,
            script_set.scripts,
            arguments.instructions or DEFAULT_INSTRUCTIONS,
        )
    )

    with agent as url:
        try:
            instructions = read_instructions(url)
        except UnnamedInstructionsError as error:
            parser.error(str(error))

        version = instructions["version"] if instructions else "UNKNOWN"
        print(
            f"instructions {version}"
            + (f" sha256={instructions['sha256']}" if instructions else ""),
            flush=True,
        )

        if arguments.instructions not in (None, version):
            parser.error(f"--instructions: the running agent has {version}")

        update()

        for case, repeat in plan:
            if _has_changed(url, instructions):
                update(stopped_early=True)
                print("STOPPED: the agent has other instructions than at the start")
                break

            try:
                result = _run(
                    url,
                    case,
                    checks.get(case["case_id"], {}),
                    arguments.runs_root,
                    arguments.timeout,
                )
            except NoFinishedAttemptError:
                parser.error("--runs-root is not the runs folder of this agent")

            runs.append({"case": case["case_id"], "repeat": repeat, **result})
            _print_run(runs[-1], arguments.repeats)
            unavailable = result["status"] in (PROVIDER_FAILURE, NO_RESPONSE)
            failures = failures + 1 if unavailable else 0
            stop = failures == FAILURES_BEFORE_STOP and len(runs) < len(plan)
            update(stop)

            if stop:
                print(f"STOPPED after {failures} runs in a row without an answer")
                break

    _print_summary(document)
    answered = [run for run in runs if run["status"] == ANSWERED]
    unexpected = sum(
        run["database"]["verdict"] != recorded.get(run["case"], ACCEPTED)
        for run in answered
    )
    text_rejected = any(run["text"]["verdict"] == REJECTED for run in answered)

    if recorded:
        print(f"{unexpected} runs differ from the recorded database verdicts")

    return 1 if unexpected or text_rejected or document["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
