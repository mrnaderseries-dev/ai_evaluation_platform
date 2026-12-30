"""Compare two versions of a shop agent server that is already running, through the whole platform.

Run: ``python -m tools.full_run.compare --agent-url URL --baseline NAME=v1|v2|v3 --candidate NAME=v1|v2|v3
--cases ID ... [--output DIR] [--yes]``. Exit code: 0 allowed, 3 another decision, 1 no usable decision, 2 wrong options.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import select

from ai_eval_platform.evaluation.run_performance import compare_versions, measure_run
from ai_eval_platform.evaluation.step_limit import StepState, check_steps
from ai_eval_platform.policy.engine import MIN_RELEASE_CASES
from ai_eval_platform.storage.agent_call_numbers import CallNumbers, call_numbers
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository
from ai_eval_platform.storage.models import (
    EvaluationCase,
    EvaluationResult,
    Event,
    PersistedPlanExecution,
    PolicyDecision,
    Run,
)

from .run import _output
from .scenarios import PreparedFromFile, RUN_EVIDENCE_POLICY, allowed_without_data
from .setup import LISTED_METRICS, FullRunError, Stack, export_cases, keep_cases, migrate, postgres

VERSIONS = ("v1", "v2", "v3")
LARGEST_PER_RUN = 12
MAX_NAME_LENGTH = 100
REPORT_SECONDS = 20
AGENT_SECONDS = 600
SPARE_SECONDS = 600
DATABASE = "comparison"
EVIDENCE = "docs/reports/shop_agent_v3.md"
SIDES = ("baseline", "candidate")
STEP_LIMIT = "STEP_LIMIT"
PERFORMANCE_NOTE = "These numbers do not change the decision, and one run per case does not show whether a difference is real."
AGENT_CALLS_NOTE = "This part does not change the decision."
STOP_TEXTS = {
    "REQUEST_LIMIT_USED_UP": "The --max-requests limit of the shop agent server is used up. It sent no further request. "
                             "Restarting the server gives a new limit, but not a new daily quota at the provider.",
    "PROVIDER_LIMIT": "The provider refused with HTTP 429: its rate limit or its daily quota is reached.",
    "PROVIDER_ERROR": "The provider refused the request or gave no usable answer. No answer was measured for this case.",
    "TIMEOUT": "The shop agent did not answer in time. It may still finish this question and use requests.",
    STEP_LIMIT: "The shop agent reached its step limit without a final answer.",
    "INVALID_OUTPUT": "The platform could not use the answer of the shop agent server.",
    "AGENT_ERROR": "The shop agent server refused the request, broke down or was not reachable.",
    "OTHER": "The platform stopped the job; the message says why.",
}
REFUSAL = re.compile(r'(?:^|: )Agent endpoint answered HTTP \d+ on attempt \d+ of \d+: \{"error": "([A-Z_]+)"')


def _pair(value: str) -> tuple[str, str]:
    name, _, version = value.rpartition("=")
    if not name or name != name.strip() or len(name) > MAX_NAME_LENGTH or version not in VERSIONS:
        raise argparse.ArgumentTypeError(f"not NAME={'|'.join(VERSIONS)}")
    return name, version


def _agent_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        usable = parts.scheme in ("http", "https") and parts.hostname and (parts.port or True)
    except ValueError:
        usable = False
    if not usable or parts.path != "/invoke" or parts.query or parts.fragment or "@" in parts.netloc:
        raise argparse.ArgumentTypeError("must look like http://127.0.0.1:8765/invoke, without credentials or a query")
    return value


def read_instructions(agent_url: str) -> Any:
    parts = urlsplit(agent_url)
    address = urlunsplit((parts.scheme, parts.netloc, "/instructions", "", ""))
    try:
        with urllib.request.urlopen(address, timeout=REPORT_SECONDS) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise FullRunError(f"GET {address} answered HTTP {error.code}.") from None
    except ValueError:
        raise FullRunError(f"GET {address} did not answer with JSON.") from None
    except OSError as error:
        raise FullRunError(f"The shop agent server did not answer at {address}: {type(error).__name__}.") from None


def served_hashes(report: Any, wanted: dict[str, str]) -> dict[str, str]:
    if isinstance(report, dict) and "agent_versions" not in report and "version" in report:
        raise FullRunError("The server serves one version for every name. Start it with --instructions-for for both names.")
    listed = report.get("agent_versions") if isinstance(report, dict) else None
    if not isinstance(listed, dict):
        raise FullRunError("The answer of the server is not an instructions report.")
    hashes = {}
    for name, version in wanted.items():
        found = listed.get(name)
        if not isinstance(found, dict):
            raise FullRunError(f"The server does not serve {name!r}. It serves: {', '.join(map(repr, listed)) or 'nothing'}.")
        if found.get("version") != version:
            raise FullRunError(f"The server serves {name!r} as {found.get('version')!r}, not as {version!r}.")
        if not re.fullmatch(r"[0-9a-f]{64}", str(found.get("sha256"))):
            raise FullRunError(f"The server gives no valid sha256 for {name!r}.")
        hashes[name] = found["sha256"]
    if len(set(hashes.values())) != len(hashes):
        raise FullRunError("Both versions have the same sha256; there is nothing to compare.")
    return hashes


def stop_kind(reason: str | None, message: str) -> str:
    if reason != "AGENT_ERROR":
        return reason if reason in STOP_TEXTS else "OTHER"
    match = REFUSAL.search(message)
    code = match.group(1) if match else None
    if code == "REQUEST_LIMIT_REACHED":
        return "REQUEST_LIMIT_USED_UP"
    if code in ("PROVIDER_UNAVAILABLE", "PROVIDER_REJECTED"):
        return "PROVIDER_LIMIT" if "The provider answered HTTP 429" in message else "PROVIDER_ERROR"
    return "AGENT_ERROR"


def _confirmed() -> bool:
    try:
        return input("Start the comparison? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _one_attempt(stack: Stack, execution_id: str) -> None:
    with stack.session() as session:
        session.get(PersistedPlanExecution, execution_id).max_attempts = 1


def _wait(prepared: PreparedFromFile, worker: subprocess.Popen[bytes], execution_id: str, runs: int) -> None:
    end = time.monotonic() + runs * AGENT_SECONDS + SPARE_SECONDS
    shown = -1
    while not prepared.ended(execution_id):
        with prepared.stack.session() as session:
            done = len(session.scalars(select(Run.run_id).where(Run.status == "completed")).all())
        if done != shown:
            print(f"  {done} of {runs} agent runs finished", flush=True)
            shown = done
        if worker.poll() is not None:
            raise FullRunError(f"The worker ended with exit code {worker.returncode}; see worker.log.")
        if time.monotonic() > end:
            raise FullRunError("The job did not end in time; see worker.log.")
        time.sleep(0.5)


def _metric(row: EvaluationResult | None) -> dict[str, Any]:
    if row is None:
        return {"state": "not measured", "feedback": None}
    status = (row.metrics or {}).get("status")
    if status == "success":
        return {"state": "passed" if row.passed else "failed", "feedback": row.evaluator_feedback}
    return {"state": str(status), "feedback": row.evaluator_feedback}


def _decision(row: Any) -> dict[str, Any]:
    details = row.details or {}
    decision = {
        "outcome": row.outcome,
        "rule": row.rule_id,
        "reasons": list(details.get("reasons") or []),
    }
    semantics = getattr(row, "decision_semantics_version", None)
    if semantics:
        decision["semantics"] = semantics
    if "run_evidence" in details:
        decision["run_evidence"] = details["run_evidence"]
    if "limitations" in details:
        decision["limitations"] = list(details.get("limitations") or [])
    return decision


def performance(
    rows: Sequence[Mapping[str, Any]], runs: Mapping[str, Any], events: Mapping[str, Sequence[Any]],
    limits: Mapping[str, int | None],
) -> dict[str, Any]:
    measured: dict[str, dict[str, Any]] = {side: {} for side in SIDES}
    versions = {side: {"version": None, "max_steps": limits[side], "runs": 0, "states": Counter()} for side in SIDES}
    checked = []
    for row in rows:
        side, case, run_id = row["side"], row["case"], row["run_id"]
        about = versions[side]
        about["version"] = row["version"]
        if run_id is None:
            measured[side][case] = None
            continue
        run, stored = runs[run_id], events.get(run_id, ())
        measured[side][case] = measure_run(stored, started_at=run.started_at, ended_at=run.completed_at)
        steps = check_steps(stored, limits[side])
        about["runs"] += 1
        about["states"][steps.state.value] += 1
        checked.append({"case": case, "side": side, "run_id": run_id, **asdict(steps)})
    return {
        "note": PERFORMANCE_NOTE,
        "measures": {name: asdict(item) for name, item in compare_versions(measured["baseline"], measured["candidate"]).items()},
        "versions": versions, "different_limits": limits["baseline"] != limits["candidate"], "runs": checked,
        "unfinished_runs": sum(
            1 for side in SIDES for run in measured[side].values() if run is not None and not run.completed
        ),
    }


def agent_calls(
    numbers: Mapping[str, CallNumbers] | None, versions: Mapping[str, str],
    names: Mapping[str, str], cases: Mapping[str, str],
) -> dict[str, Any]:
    found = {}
    for side, version_id in versions.items():
        counted = (numbers or {}).get(version_id)
        state = "not recorded" if numbers is None else "not asked" if counted is None else "asked"
        found[side] = {"version": names[side], "state": state, "planned": len(cases)}
        if counted is not None:
            found[side] |= {
                **asdict(counted),
                "asked_again_after_an_answer": [cases[case] for case in counted.asked_again_after_an_answer],
                "not_finished": [cases[case] for case in counted.not_finished],
            }
    return {"note": AGENT_CALLS_NOTE, "versions": found}


def _results_of_job(
    rows: Iterable[EvaluationResult], evaluation_run_ids: Sequence[str],
) -> dict[tuple[str, str], EvaluationResult]:
    of_job = sorted(rows, key=lambda row: row.evaluation_run_id in evaluation_run_ids)
    return {(row.run_id, row.metric_name): row for row in of_job}


def collect(prepared: PreparedFromFile, execution_id: str, names: dict[str, str]) -> dict[str, Any]:
    state = prepared.snapshot(execution_id)
    sides = {prepared.baseline: "baseline", prepared.candidate: "candidate"}
    with prepared.stack.session() as session:
        job = session.get(PersistedPlanExecution, execution_id)
        message = job.error_message or ""
        cases = {row.case_id: row.external_case_id for row in session.scalars(select(EvaluationCase))}
        decisions = [
            _decision(row)
            for row in session.scalars(select(PolicyDecision).order_by(PolicyDecision.decided_at))
        ]
        results = _results_of_job(session.scalars(select(EvaluationResult)), job.evaluation_run_ids or ())
        runs = {row.run_id: row for row in session.scalars(select(Run))}
        asked: dict[tuple[str, str], str] = {}
        stops: dict[str, str] = {}
        models, requests = set(), 0
        taken: dict[str, list[Event]] = {}
        for event in session.scalars(select(Event)):
            taken.setdefault(event.run_id, []).append(event)
            if event.event_type == "run_started":
                asked[sides[runs[event.run_id].agent_version_id], cases[event.payload["evaluation_case_id"]]] = event.run_id
            elif event.event_type == "run_failed":
                stops[event.run_id] = stop_kind(event.payload.get("stop_reason"), message)
            elif event.event_type == "model_output":
                models.add(event.payload["model_id"])
                requests += (event.payload.get("metadata") or {}).get("provider_requests") or 0
        rows = []
        for case in sorted(cases.values()):
            for side in SIDES:
                run_id = asked.get((side, case))
                rows.append({
                    "case": case, "side": side, "version": names[side], "run_id": run_id,
                    "answer": runs[run_id].final_answer if run_id else None,
                    "stop": stops.get(run_id) if run_id else None,
                    "metrics": {name: _metric(results.get((run_id, name))) for name in LISTED_METRICS},
                })
        profiles = AgentProfileRepository(session)
        limits = {
            side: stored.profile.limits.max_steps if (stored := profiles.latest(version_id)) else None
            for version_id, side in sides.items()
        }
        measured = performance(rows, runs, taken, limits)
        versions = {side: version_id for version_id, side in sides.items()}
        calls = agent_calls(call_numbers(session, execution_id), versions, names, cases)
    stopped = None
    if not decisions:
        failed = next((row for row in rows if row["stop"]), None)
        stopped = {
            "kind": failed["stop"] if failed else "OTHER", "case": failed["case"] if failed else None,
            "version": failed["version"] if failed else None, "message": message,
        }
    problems = []
    if allowed_without_data(state, len(rows) * len(LISTED_METRICS)):
        problems.append("The decision is 'allowed' although runs or measurements are missing. Do not rely on it.")
    if len(decisions) > 1:
        problems.append("There is more than one decision.")
    return {
        "decision": decisions[-1] if decisions else None, "stopped": stopped, "problems": problems, "rows": rows,
        "models": sorted(models), "provider_requests_of_stored_answers": requests, "gaps": state["gaps"],
        "performance": measured, "agent_calls": calls,
    }


def _shown(text: str) -> list[str]:
    return ["".join(sign if sign.isprintable() else "?" for sign in line) for line in text.splitlines()] or [""]


def _run_evidence_lines(evidence: Any) -> list[str]:
    if not isinstance(evidence, dict):
        return ["  run evidence: " + _shown(str(evidence))[0]]
    lines = [f"  run evidence: {evidence.get('version') or 'unknown version'}"]
    versions = evidence.get("versions")
    if isinstance(versions, list):
        for item in versions:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"    {item.get('role', '?')} {item.get('version', '?')}: "
                f"{item.get('total_runs', 0)} runs, "
                f"{item.get('measured_passes', 0)} measured passes, "
                f"{item.get('counted_passes', 0)} counted passes, "
                f"{item.get('incomplete_runs', 0)} incomplete or contradictory, "
                f"{item.get('unknown_runs', 0)} unknown"
            )
    affected = evidence.get("affected")
    if isinstance(affected, list) and affected:
        lines.append("    affected runs:")
        for item in affected:
            if not isinstance(item, dict):
                continue
            name = item.get("external_case_id") or item.get("case_id") or item.get("run_id") or "?"
            causes = ", ".join(str(cause) for cause in (item.get("causes") or []))
            detail = (
                f"      {name} ({item.get('role', '?')} {item.get('version', '?')}, "
                f"{item.get('completeness', '?')}{': ' + causes if causes else ''})"
            )
            if item.get("run_id"):
                detail += f" run {item['run_id']}"
            lines.append(_shown(detail)[0])
    claimed = evidence.get("claimed_metrics")
    if isinstance(claimed, list) and claimed:
        lines.append("    claimed metrics:")
        for item in claimed:
            if isinstance(item, dict):
                lines.append(
                    f"      {item.get('metric_name', '?')}: "
                    f"{item.get('claimed_runs', 0)} of {item.get('runs', 0)} runs"
                )
    gaps = evidence.get("capability_gaps")
    if isinstance(gaps, list) and gaps:
        lines.append("    capability gaps:")
        for item in gaps:
            message = item.get("message") if isinstance(item, dict) else item
            if message is not None:
                lines += [f"      {line}" for line in _shown(str(message))]
    return lines


def _number(value: float | None) -> str:
    if value is None:
        return "unknown"
    if 0 < value < 0.001:
        return "<0.001"
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _performance_lines(measured: dict[str, Any]) -> list[str]:
    measures = measured["measures"]
    lines = ["", "PERFORMANCE: old is the baseline, new is the candidate", f"  {measured['note']}"]
    if count := measured["unfinished_runs"]:
        who, cases, whose = ("1 run", "Its case is", "its") if count == 1 else (f"{count} runs", "Their cases are", "their")
        lines.append(
            f"  {who} did not finish. {cases} left out of the medians, ratios and pairs; {whose} steps are still counted below."
        )
    lines.append(f"  {'measure':<15} {'median old':>12} {'median new':>12} {'median ratio':>13} {'pairs':>6}")
    for name, item in measures.items():
        lines.append(
            f"  {name:<15} {_number(item['old_median']):>12} {_number(item['new_median']):>12} "
            f"{_number(item['median_ratio']):>13} {item['pair_count']:>6}"
        )
    for name, item in measures.items():
        if item["old_p95"] is not None and item["new_p95"] is not None:
            lines.append(f"  {name}: 95th percentile old {_number(item['old_p95'])}, new {_number(item['new_p95'])}")
    for name, item in measures.items():
        if item["zero_old_cases"]:
            count = len(item["zero_old_cases"])
            lines.append(f"  {name}: the ratio leaves out {count} pair{'s' if count > 1 else ''} with an old value of 0")
    left_out: dict[tuple[tuple[str, str], ...], list[str]] = {}
    for name, item in measures.items():
        left_out.setdefault(tuple((case["reason"], case["case_id"]) for case in item["excluded"]), []).append(name)
    for excluded, names in left_out.items():
        if excluded:
            lines.append(f"  cases left out of {', '.join(names)}:")
            for reason in sorted({reason for reason, _case in excluded}):
                lines.append(f"    {reason}: {', '.join(case for found, case in excluded if found == reason)}")
    lines.append("  steps, one for each model_output event:")
    for side, about in measured["versions"].items():
        over = [item["case"] for item in measured["runs"] if item["side"] == side and item["state"] == StepState.OVER]
        limit = "no limit" if about["max_steps"] is None else f"limit {about['max_steps']}"
        unknown = about["states"].get(StepState.UNKNOWN.value, 0)
        lines.append(
            f"    {side} {about['version']}: {limit}, {len(over)} of {about['runs']} runs OVER"
            + (f" ({', '.join(over)})" if over else "") + (f", {unknown} UNKNOWN" if unknown else "")
        )
    if measured["different_limits"]:
        lines.append("    The two versions have different step limits.")
    return lines


def _repeat_text(repeat: dict[str, Any]) -> str:
    return f"{repeat['count']} {repeat['cause']} after {repeat['after_failure'] or 'no failure'}"


def _agent_call_lines(calls: dict[str, Any]) -> list[str]:
    lines = ["", "REACHING THE AGENT: a wrong answer counts as a success here", f"  {calls['note']}"]
    for side, item in calls["versions"].items():
        if item["state"] != "asked":
            planned = f", {item['planned']} planned cases" if item["state"] == "not asked" else ""
            lines.append(f"  {side} {item['version']}: {item['state']}{planned}")
            continue
        lines.append(
            f"  {side} {item['version']}: asked {item['asked']} of {item['planned']} planned cases, "
            f"reached at the first attempt {item['first_success']} of {item['asked']}, "
            f"at the last attempt {item['final_success']} of {item['asked']}"
        )
        lines.append(f"    repeats: {', '.join(_repeat_text(repeat) for repeat in item['repeats']) or 'none'}")
        if again := item["asked_again_after_an_answer"]:
            lines.append(f"    asked again although already answered: {len(again)} ({', '.join(again)})")
        if still_open := item["not_finished"]:
            lines.append(f"    not finished, counted as neither: {len(still_open)} ({', '.join(still_open)})")
    return lines


def result_lines(result: dict[str, Any]) -> list[str]:
    decision, stopped = result["decision"], result["stopped"]
    lines = [""]
    if decision is None:
        lines.append(f"NO DECISION: {stopped['kind']}. {STOP_TEXTS[stopped['kind']]}")
        if stopped["case"]:
            lines.append(f"  stopped at case {stopped['case']}, version {stopped['version']}")
        lines += [f"  message: {line}" for line in _shown(stopped["message"])]
        lines.append("  This says nothing about the quality of either version.")
    else:
        lines.append(f"DECISION: {decision['outcome'].upper()} (rule {decision['rule']})")
        semantics = decision.get("semantics")
        if semantics:
            lines.append(f"  rules version: {semantics}")
        lines += [f"  - {line}" for reason in decision["reasons"] for line in _shown(str(reason))]
        if decision.get("run_evidence") is not None:
            lines += _run_evidence_lines(decision["run_evidence"])
        limitations = decision.get("limitations")
        if limitations:
            lines.append("  limitations:")
            for limitation in limitations:
                lines += [f"    - {line}" for line in _shown(str(limitation))]
    lines += [f"PROBLEM: {problem}" for problem in result["problems"]]
    if result.get("performance"):
        lines += _performance_lines(result["performance"])
    if result.get("agent_calls"):
        lines += _agent_call_lines(result["agent_calls"])

    lines += ["", f"  {'case':<34} {'version':<20} " + " ".join(f"{name:<17}" for name in LISTED_METRICS)]
    for row in result["rows"]:
        version = f"{row['version']} ({row['side'][0]})"
        cells = " ".join(f"{row['metrics'][name]['state']:<17}" for name in LISTED_METRICS)
        lines.append(f"  {row['case']:<34} {version:<20} {cells}{row['stop'] or ''}".rstrip())
    lines.append("  (b) baseline, (c) candidate")

    for row in result["rows"]:
        notable = {name: item for name, item in row["metrics"].items() if item["state"] not in ("passed", "not measured")}
        if not notable:
            continue
        lines += ["", f"{row['case']}, version {row['version']} ({row['side']})"]
        for name, item in notable.items():
            lines += [f"  {name} {item['state']}: {line}" for line in _shown(item["feedback"] or "no detail")]
        lines.append("  answer:")
        lines += [f"    | {line}" for line in _shown(row["answer"])] if row["answer"] is not None else ["    (none stored)"]

    lines += [
        "", f"models that answered: {', '.join(result['models']) or 'none'}",
        f"provider requests behind the stored answers: {result['provider_requests_of_stored_answers']}"
        " (a run that stopped is not counted)",
    ]
    return lines


def exit_code(result: dict[str, Any]) -> int:
    if result["decision"] is None or result["problems"]:
        return 1
    return 0 if result["decision"]["outcome"] == "allowed" else 3


def _about(name: str, sha256: str) -> tuple[str, dict[str, Any]]:
    return name, {
        "code_hash": sha256, "prompt_version": "part-of-the-code-hash", "model_name": "model-of-the-shop-agent-server",
    }


def evaluate(output: Path, agent_url: str, cases: Path, versions: Any, runs: int) -> dict[str, Any]:
    with postgres() as server:
        server.create(DATABASE)
        migrate(server.url(DATABASE), output)
        stack = Stack(DATABASE, server, output, Path(sys.executable))
        try:
            prepared = PreparedFromFile(
                stack, agent_url, cases, LISTED_METRICS, versions=versions, evidence=EVIDENCE,
                policy=RUN_EVIDENCE_POLICY,
            )
            execution_id = prepared.job()
            _one_attempt(stack, execution_id)
            worker = stack.start_worker(
                agent_url, AI_EVAL_AGENT_MAX_ATTEMPTS="1", AI_EVAL_AGENT_TIMEOUT_SECONDS=str(AGENT_SECONDS),
                **RUN_EVIDENCE_POLICY,
            )
            _wait(prepared, worker, execution_id, runs)
            return collect(prepared, execution_id, {side: versions[at][0] for at, side in enumerate(SIDES)})
        finally:
            stack.close()


def _compare(arguments: argparse.Namespace) -> int:
    (baseline, first), (candidate, second) = arguments.baseline, arguments.candidate
    if baseline == candidate:
        raise FullRunError("Baseline and candidate have the same name.")
    if first == second:
        raise FullRunError("Baseline and candidate are the same version of the shop agent.")
    hashes = served_hashes(read_instructions(arguments.agent_url), {baseline: first, candidate: second})
    with tempfile.TemporaryDirectory(prefix="shop-cases-") as folder:
        exported = export_cases(sys.executable, Path(folder) / "exported.json")
        chosen = keep_cases(exported, Path(folder) / "chosen.json", arguments.cases).read_bytes()

    count = len(arguments.cases)
    scope = {"cases": count, "agent_runs": 2 * count, "largest_provider_requests": 2 * count * LARGEST_PER_RUN}
    print(f"baseline {baseline} = {first}, sha256 {hashes[baseline]}")
    print(f"candidate {candidate} = {second}, sha256 {hashes[candidate]}")
    print(f"{count} cases, {scope['agent_runs']} agent runs, at most {scope['largest_provider_requests']} provider requests "
          f"({LARGEST_PER_RUN} for each run). The --max-requests of the server can stop it earlier.")
    if count < MIN_RELEASE_CASES:
        print(f"Warning: the platform allows a release only with at least {MIN_RELEASE_CASES} cases.")
    if not arguments.yes and not _confirmed():
        print("Not started. No case was sent.")
        return 1

    output = _output(arguments.output)
    print(f"output: {output}", flush=True)
    cases = output / "cases.json"
    cases.write_bytes(chosen)
    versions = (_about(baseline, hashes[baseline]), _about(candidate, hashes[candidate]))
    result = {
        "scope": scope,
        "baseline": {"name": baseline, "version": first, "sha256": hashes[baseline]},
        "candidate": {"name": candidate, "version": second, "sha256": hashes[candidate]},
        **evaluate(output, arguments.agent_url, cases, versions, scope["agent_runs"]),
    }
    (output / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n".join(result_lines(result)))
    return exit_code(result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.full_run.compare")
    parser.add_argument("--agent-url", type=_agent_url, required=True, help="address of the running shop agent, with /invoke")
    for side in SIDES:
        parser.add_argument(f"--{side}", type=_pair, required=True, metavar="NAME=" + "|".join(VERSIONS))
    parser.add_argument("--cases", nargs="+", required=True, metavar="CASE_ID")
    parser.add_argument("--output", type=Path, help="new or empty folder outside the repository")
    parser.add_argument("--yes", action="store_true", help="start without asking")
    arguments = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    try:
        return _compare(arguments)
    except FullRunError as error:
        print(f"compare: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        print("compare: stopped. The shop agent may still finish its current question.", file=sys.stderr)
    except Exception as error:
        print(f"compare: {type(error).__name__}: {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
