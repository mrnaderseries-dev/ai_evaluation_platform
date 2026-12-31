from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.storage.models import (
    CoverageGapOccurrence,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    Event,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    PolicyDecision,
    Run,
)

from .faults import (
    FaultProxy,
    HoldOnce,
    broken_second_event,
    claimed_stop_without_support,
    connection_closes_mid_answer as close_connection_mid_answer,
    not_json_body,
    server_error_once,
    slow_for,
    step_limit_then_answer as claim_step_limit_then_answer,
    unauthorized_for,
    unchanged,
    unknown_claimed_stop_code as unknown_claimed_code_fault,
    without_second_event,
)
from .setup import (
    EXPORTED_METRICS,
    EXPORTED_SETS,
    LISTED_METRICS,
    SHOP_AGENT,
    Source,
    Stack,
    add_dataset,
    add_profile,
    add_tenant,
    cases_without_answer_text,
    child_environment,
    default_sources,
    export_cases,
    exported_sources,
    shop_cases,
    shop_profile,
    wait_for,
    with_every_answer_text,
    with_scripted_answers,
    without_one_answer_text,
)

FINISHED = ("completed", "failed")
FAULT_CASE = 3
STOP_AFTER_RUNS = 3
HELD_REQUEST = 14
JOB_SECONDS = 900
RUN_EVIDENCE_POLICY = {"AI_EVAL_POLICY_RUN_EVIDENCE": "enforced", "AI_EVAL_POLICY_VERSION": "5.0.0-full-run"}
OWN_TYPE = "tool_agent"


@dataclass
class Report:
    scenario: str
    title: str
    states: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: dict[str, Any] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    expected_measurements: int = field(default_factory=lambda: 2 * len(shop_cases()))

    def expect(self, condition: bool, message: str) -> None:
        if not condition:
            self.problems.append(message)


def _count(rows: Any) -> dict[str, int]:
    return dict(sorted(Counter(" ".join(str(part) for part in row) for row in rows).items()))


def snapshot(stack: Stack, api: Any = None, execution_id: str | None = None) -> dict[str, Any]:
    with stack.session() as session:
        jobs = list(session.scalars(select(PersistedPlanExecution).order_by(PersistedPlanExecution.created_at)))
        final_events = list(session.execute(
            select(Event.run_id, Event.event_type, Event.payload).where(
                Event.event_type.in_(("run_completed", "run_failed"))
            )
        ))
        reasons = {run_id: payload.get("stop_reason") for run_id, _event_type, payload in final_events}
        claimed = Counter(
            payload.get("claimed_stop_code")
            for _run_id, event_type, payload in final_events
            if event_type == "run_failed" and payload.get("claimed_stop_code") is not None
        )
        runs = session.execute(select(Run.run_id, Run.status, Run.completeness)).all()
        used = [run_id for job in jobs for run_id in job.evaluation_run_ids or ()]
        state = {
            "jobs": [
                {"status": job.status, "attempts": job.attempt_count, "error": (job.error_message or "")[-240:]}
                for job in jobs
            ],
            "runs": _count((status, reasons.get(run_id, "-"), completeness) for run_id, status, completeness in runs),
            "claimed_codes": dict(sorted(claimed.items())),
            "evaluation_runs": _count(session.execute(select(EvaluationRun.status)).all()),
            "gaps": _count(session.execute(
                select(CoverageGapOccurrence.kind, CoverageGapOccurrence.code, CoverageGapOccurrence.stage)
            ).all()),
            "decisions": [
                {"outcome": row.outcome, "rule": row.rule_id, "reasons": (row.details or {}).get("reasons"),
                 "semantics": row.decision_semantics_version, "limitations": (row.details or {}).get("limitations")}
                for row in session.scalars(select(PolicyDecision).order_by(PolicyDecision.decided_at))
            ],
            "bad_runs_behind_the_job": session.scalar(
                select(func.count(func.distinct(Run.run_id)))
                .join(EvaluationResult, EvaluationResult.run_id == Run.run_id)
                .where(
                    EvaluationResult.evaluation_run_id.in_(used),
                    Run.completeness.in_(("INCOMPLETE", "CONTRADICTORY")),
                )
            ),
            "measured_cases_behind_the_job": sum(
                1 for row in session.scalars(
                    select(EvaluationResult).where(EvaluationResult.evaluation_run_id.in_(used))
                ) if (row.metrics or {}).get("status") == "success"
            ),
        }
    if api is not None and execution_id is not None:
        state["api_status"] = api.call("GET", f"/api/v1/executions/{execution_id}")[1].get("status")
    return state


def allowed_without_data(state: dict[str, Any], expected: int) -> bool:
    outcomes = {str(item["outcome"]).lower() for item in state["decisions"]} | {str(state.get("api_status")).lower()}
    return "allowed" in outcomes and (
        state["measured_cases_behind_the_job"] < expected or state["bad_runs_behind_the_job"] > 0
    )


class Prepared:
    def __init__(
        self, stack: Stack, agent_url: str, *, write_handling: str | None = "ISOLATED_COPY",
        policy: dict[str, str] | None = None,
    ) -> None:
        self.stack = stack
        self.agent_url = agent_url
        self.cases = shop_cases()
        with stack.session() as session:
            tenant_id = add_tenant(session)
            add_dataset(session, tenant_id, self.cases)
        self.api = stack.start_api(agent_url, tenant_id, **(policy or {}))
        self.baseline = self.api.register("1", None)
        self.candidate = self.api.register("2", self.baseline)
        with stack.session() as session:
            for version_id in (self.baseline, self.candidate):
                add_profile(session, version_id, write_handling=write_handling)

    def trigger(self) -> tuple[int, dict[str, Any]]:
        return self.api.call("POST", "/api/v1/evaluations/trigger", {"agent_version_id": self.candidate})

    def job(self) -> str:
        status, answer = self.trigger()
        if status != 202:
            raise RuntimeError(f"The trigger answered {status}: {answer}")
        return answer["execution_id"]

    def ended(self, execution_id: str) -> bool:
        with self.stack.session() as session:
            row = session.get(PersistedPlanExecution, execution_id)
            if row.status == "completed":
                return row.error_type is not None or bool(session.scalar(select(func.count()).select_from(PolicyDecision)))
            return row.status == "failed"

    def finished(self, execution_id: str) -> None:
        wait_for("The end of the job", lambda: self.ended(execution_id), seconds=JOB_SECONDS, pause=0.2)

    def snapshot(self, execution_id: str | None = None) -> dict[str, Any]:
        return snapshot(self.stack, self.api, execution_id)


class PreparedFromFile(Prepared):
    def __init__(
        self, stack: Stack, agent_url: str, cases: Path, metrics: tuple[str, ...], *,
        versions: tuple[tuple[str, dict[str, Any]], tuple[str, dict[str, Any]]] = (("1", {}), ("2", {})),
        evidence: str = "docs/reports/shop_agent_v2.md",
        agent_type: str = "agentic_rag", covers: tuple[str, ...] = (), policy: dict[str, str] | None = None,
    ) -> None:
        self.stack = stack
        self.agent_url = agent_url
        with stack.session() as session:
            tenant_id = add_tenant(session)
        self.imported = stack.command(
            "import_dataset", "--tenant-id", tenant_id, "--file", str(cases), "--version", "1",
            "--quality-status", "validated", "--evidence", evidence,
            "--covers-requirement", *(() if metrics == LISTED_METRICS else ("answer_correctness",)), *LISTED_METRICS, *covers,
            "--covers-metric", *metrics, *(("--covers-capability", "tool_use") if covers else ()),
        )
        self.api = stack.start_api(agent_url, tenant_id, **(policy or {}))
        (baseline, about_baseline), (candidate, about_candidate) = versions
        self.baseline = self.api.register(baseline, None, metrics, agent_type=agent_type, **about_baseline)
        self.candidate = self.api.register(candidate, self.baseline, metrics, agent_type=agent_type, **about_candidate)
        profile = stack.output / "profile.json"
        profile.write_text(
            json.dumps(shop_profile("1", "ISOLATED_COPY").model_dump(mode="json", exclude_none=True)), encoding="utf-8"
        )
        for version_id in (self.baseline, self.candidate):
            stack.command(
                "store_profile", "--tenant-id", tenant_id, "--agent-version-id", version_id, "--file", str(profile)
            )


def _shop_verdicts(stack: Stack, python: str, names: dict[str, Source]) -> dict[str, int]:
    with stack.session() as session:
        pairs = [
            (names[event.payload["input_text"]], event.run_id)
            for event in session.scalars(select(Event).where(Event.event_type == "run_started"))
        ]

    def verdict(pair: tuple[Source, str]) -> str:
        source, run_id = pair
        done = subprocess.run(
            [python, "-m", "shop_agent.checker", "--case", source.case_id, "--run-id", run_id,
             "--runs-root", str(stack.runs_of(source.script_set)),
             *(() if source.script_set is None else ("--scripts", source.script_set))],
            cwd=SHOP_AGENT, env=child_environment(PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True, text=True, timeout=60,
        )
        return (done.stdout.strip().splitlines() or ["NO_VERDICT"])[-1]

    with ThreadPoolExecutor(3) as pool:
        return dict(Counter(pool.map(verdict, pairs)))


def _measurements(stack: Stack, baseline: str) -> tuple[dict[str, Any], list[Any]]:
    with stack.session() as session:
        versions = dict(session.execute(select(EvaluationRun.evaluation_run_id, EvaluationRun.agent_version_id)).all())
        names = dict(session.execute(select(EvaluationCase.case_id, EvaluationCase.external_case_id)).all())
        results = sorted(
            ("baseline" if versions[row.evaluation_run_id] == baseline else "candidate",
             names[row.case_id], row.metric_name, str((row.metrics or {}).get("status")), str(row.score), str(row.passed))
            for row in session.scalars(select(EvaluationResult))
        )
        events = sorted(
            [event_type, producer, basis, count]
            for event_type, producer, basis, count in session.execute(
                select(Event.event_type, Event.producer_id, Event.evidence_basis, func.count())
                .group_by(Event.event_type, Event.producer_id, Event.evidence_basis)
            )
        )
    summary = {
        "metrics": _count((side, metric, status, score) for side, _case, metric, status, score, _passed in results),
        "events": {f"{name} {producer} {basis}": count for name, producer, basis, count in events},
    }
    return summary, [results, events]


def complete(stack: Stack, report: Report, policy: dict[str, str] | None = None) -> None:
    _agent, url = stack.start_agent()
    prepared = Prepared(stack, url, policy=policy)
    execution_id = prepared.job()
    report.states["after the trigger"] = prepared.snapshot(execution_id)
    stack.start_worker(url, **(policy or {}))
    prepared.finished(execution_id)
    state = report.states["end"] = prepared.snapshot(execution_id)
    summary, measured = _measurements(stack, prepared.baseline)
    report.notes.update(summary)
    report.notes["shop database verdicts"] = _shop_verdicts(stack, str(stack._agent_python), default_sources())
    report.notes["comparisons over the API"] = len(
        prepared.api.call("GET", f"/evaluations/{execution_id}/comparisons")[1]
    )
    report.notes["repeatable part"] = content_hash([
        measured, state["runs"], state["gaps"],
        [[item["outcome"], item["rule"]] for item in state["decisions"]], report.notes["shop database verdicts"],
    ])
    both = 2 * len(prepared.cases)
    report.expect(state["runs"] == {"completed COMPLETED COMPLETE": both}, "not every run is complete")
    report.expect(state["measured_cases_behind_the_job"] == both, "not every case was measured")
    report.expect(len(state["decisions"]) == 1, "there is not exactly one decision")
    report.expect(report.notes["shop database verdicts"] == {"ACCEPTED": both}, "a shop database is wrong")


def expected_decision(cases: Path) -> tuple[str, str] | None:
    missing = len(cases_without_answer_text(cases))
    if missing == len(json.loads(cases.read_text(encoding="utf-8"))["cases"]):
        return None
    return ("inconclusive", "measurement_success_ratio_insufficient") if missing else (
        "allowed", "all_requirements_satisfied"
    )


def _exported(
    stack: Stack, report: Report, metrics: tuple[str, ...], name: str = "",
    prepare: Callable[[Path, Path], Path] | None = None, *, policy: dict[str, str] | None = None, **registration: Any,
) -> tuple[dict[str, Any], Path]:
    sources = exported_sources()
    urls = {name: stack.start_agent(name)[1] for name in EXPORTED_SETS}
    cases = export_cases(stack._agent_python, stack.output / "cases-for-platform.json")
    if prepare is not None:
        cases = prepare(cases, stack.output / name)
    runs = 2 * len(sources)
    report.expected_measurements = runs * len(metrics)
    with FaultProxy({question: urls[source.script_set] for question, source in sources.items()}) as proxy:
        prepared = PreparedFromFile(stack, proxy.url, cases, metrics, policy=policy, **registration)
        execution_id = prepared.job()
        stack.start_worker(proxy.url, **(policy or {}))
        prepared.finished(execution_id)
        report.notes["agent requests"] = proxy.requests
        state = report.states["end"] = prepared.snapshot(execution_id)
    summary, (results, _events) = _measurements(stack, prepared.baseline)
    report.notes.update(summary)
    report.notes["not measured"] = _by_metric(results, "unavailable")
    report.notes["failed"] = _by_metric([row for row in results if row[5] == "False"], "success")
    report.notes["shop database verdicts"] = _shop_verdicts(stack, str(stack._agent_python), sources)
    report.expect(report.notes["agent requests"] == runs, "the agent was not asked once for each case and version")
    report.expect(state["runs"] == {"completed COMPLETED COMPLETE": runs}, "not every run is complete")
    report.expect(report.notes["shop database verdicts"] == {"ACCEPTED": runs}, "a shop database is wrong")
    report.expect({row[2] for row in results} == set(metrics), "other metrics than the listed ones were measured")
    missing = sorted(cases_without_answer_text(cases))
    for side in ("baseline", "candidate"):
        found = report.notes["not measured"].get(f"{side} answer_text", [])
        report.expect(found == missing, f"{side}: answer_text is not missing exactly where the file declares none")
    return state, cases


def _decided_by_the_file(report: Report, state: dict[str, Any], cases: Path) -> None:
    expected = expected_decision(cases)
    report.notes["expected from the file"] = expected
    report.expect(
        [(item["outcome"], item["rule"]) for item in state["decisions"]] == ([] if expected is None else [expected]),
        "the decision does not follow from the answer_text declarations in the file",
    )


def _by_metric(results: list[Any], wanted: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for side, case, metric, status, _score, _passed in results:
        if status == wanted:
            found.setdefault(f"{side} {metric}", []).append(case)
    return found


def exported_cases(stack: Stack, report: Report) -> None:
    state, _cases = _exported(stack, report, EXPORTED_METRICS)
    report.expect(state["decisions"] == [], "a decision exists although exact_match was never measured")
    report.expect([(job["status"], job["attempts"]) for job in state["jobs"]] == [("completed", 0)],
                  "the job did not end after its first attempt")
    report.expect("unmeasured:exact_match" in state["jobs"][0]["error"], "the job does not name exact_match")


def exported_cases_with_answers(stack: Stack, report: Report) -> None:
    state, cases = _exported(stack, report, EXPORTED_METRICS, "cases-with-answers.json", with_scripted_answers)
    _decided_by_the_file(report, state, cases)


def exported_cases_listed_metrics(stack: Stack, report: Report) -> None:
    state, cases = _exported(stack, report, LISTED_METRICS)
    _decided_by_the_file(report, state, cases)


def exported_cases_all_declared(stack: Stack, report: Report) -> None:
    state, cases = _exported(stack, report, LISTED_METRICS, "cases-all-declared.json", with_every_answer_text)
    report.expect(expected_decision(cases) == ("allowed", "all_requirements_satisfied"), "a declaration is missing")
    _decided_by_the_file(report, state, cases)


def exported_cases_one_undeclared(stack: Stack, report: Report) -> None:
    def prepare(source: Path, path: Path) -> Path:
        return without_one_answer_text(with_every_answer_text(source, path), path)

    state, cases = _exported(stack, report, LISTED_METRICS, "cases-one-undeclared.json", prepare)
    report.expect(len(cases_without_answer_text(cases)) == 1, "not exactly one declaration is missing")
    _decided_by_the_file(report, state, cases)


def _no_decision(report: Report, state: dict[str, Any], attempts: int) -> None:
    report.expect(state["decisions"] == [], "a decision exists although data is missing")
    report.expect(state["api_status"] == "failed", "the API does not report the job as failed")
    report.expect([(job["status"], job["attempts"]) for job in state["jobs"]] == [("failed", attempts)],
                  f"the job did not fail after {attempts} attempt(s)")


def agent_stopped(stack: Stack, report: Report) -> None:
    agent, url = stack.start_agent()
    prepared = Prepared(stack, url)
    execution_id = prepared.job()
    stack.start_worker(url)

    def some_runs() -> bool:
        with stack.session() as session:
            return session.scalar(
                select(func.count()).select_from(Run).where(Run.status == "completed")
            ) >= STOP_AFTER_RUNS

    wait_for("The first runs", some_runs, pause=0.02)
    stack.processes.kill(agent)
    prepared.finished(execution_id)
    state = report.states["end"] = prepared.snapshot(execution_id)
    _no_decision(report, state, 2)
    report.expect(any("AGENT_ERROR" in name for name in state["runs"]), "no run says AGENT_ERROR")


def agent_slow(stack: Stack, report: Report) -> None:
    _agent, url = stack.start_agent()
    with FaultProxy(url, slow_for(shop_cases()[FAULT_CASE]["question"], 6)) as proxy:
        prepared = Prepared(stack, proxy.url)
        execution_id = prepared.job()
        stack.start_worker(proxy.url, AI_EVAL_AGENT_TIMEOUT_SECONDS="4")
        prepared.finished(execution_id)
        state = report.states["end"] = prepared.snapshot(execution_id)
    _no_decision(report, state, 1)
    report.expect(any("TIMEOUT" in name for name in state["runs"]), "no run says TIMEOUT")


def worker_killed(stack: Stack, report: Report) -> None:
    _agent, url = stack.start_agent()
    hold = HoldOnce(HELD_REQUEST)
    lease = {"AI_EVAL_WORKER_LEASE_SECONDS": "8", "AI_EVAL_WORKER_LEASE_RENEW_SECONDS": "2"}
    with FaultProxy(url, hold) as proxy:
        prepared = Prepared(stack, proxy.url)
        execution_id = prepared.job()
        first = stack.start_worker(proxy.url, "worker-1", **lease)
        wait_for("The held request", hold.reached.is_set)
        stack.processes.kill(first)
        between = report.states["after the kill"] = prepared.snapshot(execution_id)
        hold.release.set()
        stack.start_worker(proxy.url, "worker-2", **lease)
        prepared.finished(execution_id)
        report.notes["agent requests"] = proxy.requests
        state = report.states["after a second worker took over"] = prepared.snapshot(execution_id)
    report.expect(between["decisions"] == [] and between["api_status"] != "allowed", "a decision exists after the kill")
    report.expect(any("WORKER_LOST" in name for name in state["runs"]), "the lost run is not closed as WORKER_LOST")
    report.expect(state["measured_cases_behind_the_job"] == 2 * len(prepared.cases), "the second worker left a hole")
    report.expect([(job["status"], job["attempts"]) for job in state["jobs"]] == [("completed", 1)],
                  "the lost attempt was not counted once")
    report.expect(report.notes["agent requests"] == 2 * len(prepared.cases) + 1,
                  "not only the interrupted request was asked again")


def events_refused(stack: Stack, report: Report) -> None:
    _agent, url = stack.start_agent()
    with FaultProxy(url, broken_second_event(shop_cases()[FAULT_CASE]["question"])) as proxy:
        prepared = Prepared(stack, proxy.url)
        execution_id = prepared.job()
        stack.start_worker(proxy.url)
        prepared.finished(execution_id)
        state = report.states["end"] = prepared.snapshot(execution_id)
    _no_decision(report, state, 1)
    report.expect(any(name.startswith("EVENT_REFUSED") for name in state["gaps"]), "no EVENT_REFUSED gap")


def event_missing(stack: Stack, report: Report, policy: dict[str, str] | None = None) -> None:
    _agent, url = stack.start_agent()
    with FaultProxy(url, without_second_event(shop_cases()[FAULT_CASE]["question"])) as proxy:
        prepared = Prepared(stack, proxy.url, policy=policy)
        execution_id = prepared.job()
        stack.start_worker(proxy.url, **(policy or {}))
        prepared.finished(execution_id)
        state = report.states["end"] = prepared.snapshot(execution_id)
    report.expect(any(name.startswith("RUN_") for name in state["gaps"]), "no gap names the hole")


def _field_missing(runs: int) -> dict[str, int]:
    return {
        "FIELD_MISSING requested_model_version storage": runs,
        "FIELD_MISSING run_settings storage": runs,
        "FIELD_MISSING tool_versions storage": runs,
    }


def _failed_calls(code: str, runs: int) -> dict[str, int]:
    return {f"AGENT_CALL_FAILED {code} execution": runs}


def _failed_without_decision(report: Report, state: dict[str, Any], attempts: int) -> None:
    report.expect(state["decisions"] == [], "a decision exists although the job failed")
    report.expect(state["api_status"] == "failed", "the API does not report the job as failed")
    report.expect(
        [(job["status"], job["attempts"]) for job in state["jobs"]] == [("failed", attempts)],
        f"the job did not fail after {attempts} attempt(s)",
    )


def _fault_job(stack: Stack, report: Report, fault: Callable[[str], Any]) -> dict[str, Any]:
    _agent, url = stack.start_agent()
    question = shop_cases()[FAULT_CASE]["question"]
    report.notes["fault case"] = shop_cases()[FAULT_CASE]["case_id"]
    with FaultProxy(url, fault(question)) as proxy:
        prepared = Prepared(stack, proxy.url)
        execution_id = prepared.job()
        stack.start_worker(proxy.url)
        prepared.finished(execution_id)
        state = report.states["end"] = prepared.snapshot(execution_id)
        report.notes["agent requests"] = proxy.requests
        report.notes["agent requests for the fault case"] = proxy.requests_for(question)
    return state


def http_401_every_call(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, unauthorized_for)
    _failed_without_decision(report, state, 1)
    report.expect(report.notes["agent requests"] == 6, "the agent was not asked 6 times")
    report.expect(report.notes["agent requests for the fault case"] == 1, "the fault case was asked again")
    report.expect(
        state["runs"] == {"completed COMPLETED COMPLETE": 5, "failed AGENT_ERROR COMPLETE": 1},
        "the runs do not show one AGENT_ERROR failure",
    )
    report.expect(state["claimed_codes"] == {}, "a claimed stop code was stored")
    report.expect(state["gaps"] == {**_field_missing(6), **_failed_calls("AUTH_REJECTED", 1)}, "the 401 left other gaps")


def http_500_once(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, server_error_once)
    report.expect(report.notes["agent requests"] == 21, "the agent was not asked 21 times")
    report.expect(report.notes["agent requests for the fault case"] == 3, "the fault case was not asked 3 times")
    report.expect(
        [(job["status"], job["attempts"]) for job in state["jobs"]] == [("completed", 0)],
        "the job did not end after its first attempt",
    )
    report.expect(state["runs"] == {"completed COMPLETED COMPLETE": 20}, "not every run is complete")
    report.expect(state["claimed_codes"] == {}, "a claimed stop code was stored")
    report.expect(state["gaps"] == {**_field_missing(20), **_failed_calls("SERVER_ERROR", 1)}, "the repaired 500 left other gaps")
    report.expect(
        [(item["outcome"], item["rule"]) for item in state["decisions"]]
        == [("allowed", "all_requirements_satisfied")],
        "the repaired 500 was not allowed",
    )
    report.expect(state["measured_cases_behind_the_job"] == 20, "not every case was measured")
    report.expect(state["bad_runs_behind_the_job"] == 0, "a run behind the job is incomplete")


def connection_closes_mid_answer(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, close_connection_mid_answer)
    _failed_without_decision(report, state, 2)
    report.expect(report.notes["agent requests"] == 8, "the agent was not asked 8 times")
    report.expect(report.notes["agent requests for the fault case"] == 3, "the fault case was not asked 3 times")
    report.expect(
        state["runs"] == {"completed COMPLETED COMPLETE": 5, "failed AGENT_ERROR COMPLETE": 2},
        "the runs do not show two AGENT_ERROR failures",
    )
    report.expect(state["claimed_codes"] == {}, "a claimed stop code was stored")
    report.expect(state["gaps"] == {**_field_missing(7), **_failed_calls("CONNECTION_LOST", 2)}, "the connection loss left other gaps")


def body_not_json(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, not_json_body)
    _failed_without_decision(report, state, 1)
    report.expect(report.notes["agent requests"] == 6, "the agent was not asked 6 times")
    report.expect(report.notes["agent requests for the fault case"] == 1, "the fault case was asked again")
    report.expect(
        state["runs"] == {"completed COMPLETED COMPLETE": 5, "failed INVALID_OUTPUT COMPLETE": 1},
        "the runs do not show one INVALID_OUTPUT failure",
    )
    report.expect(state["claimed_codes"] == {}, "a claimed stop code was stored")
    report.expect(state["gaps"] == {**_field_missing(6), **_failed_calls("INVALID_RESPONSE", 1)}, "the bad body left other gaps")


def step_limit_then_answer(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, claim_step_limit_then_answer)
    _failed_without_decision(report, state, 1)
    report.expect(report.notes["agent requests"] == 6, "the agent was not asked 6 times")
    report.expect(report.notes["agent requests for the fault case"] == 1, "the right answer was asked for")
    report.expect(
        state["runs"] == {"completed COMPLETED COMPLETE": 5, "failed STEP_LIMIT COMPLETE": 1},
        "the run does not say STEP_LIMIT",
    )
    report.expect(state["claimed_codes"] == {}, "a claimed stop code was stored")
    report.expect(state["gaps"] == _field_missing(6), "the step limit left other gaps")


def claimed_model_unavailable_without_support(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, claimed_stop_without_support)
    _failed_without_decision(report, state, 1)
    report.expect(report.notes["agent requests"] == 6, "the agent was not asked 6 times")
    report.expect(report.notes["agent requests for the fault case"] == 1, "the fault case was asked again")
    report.expect(
        state["runs"] == {"completed COMPLETED COMPLETE": 5, "failed AGENT_ERROR COMPLETE": 1},
        "the run does not show one AGENT_ERROR failure",
    )
    report.expect(state["claimed_codes"] == {"MODEL_UNAVAILABLE": 1}, "the claimed code was not stored")
    report.expect(state["gaps"] == _field_missing(6), "the unsupported claim left other gaps")


def unknown_claimed_stop_code(stack: Stack, report: Report) -> None:
    state = _fault_job(stack, report, unknown_claimed_code_fault)
    _failed_without_decision(report, state, 1)
    report.expect(report.notes["agent requests"] == 6, "the agent was not asked 6 times")
    report.expect(report.notes["agent requests for the fault case"] == 1, "the fault case was asked again")
    report.expect(
        state["runs"] == {"completed COMPLETED COMPLETE": 5, "failed INVALID_OUTPUT COMPLETE": 1},
        "the runs do not show one INVALID_OUTPUT failure",
    )
    report.expect(state["claimed_codes"] == {}, "the unknown claimed code was stored")
    expected_gaps = {**_field_missing(6), "EVENT_REFUSED OUT_OF_COFFEE agent_output": 1}
    report.expect(state["gaps"] == expected_gaps, "the unknown claimed code did not leave one gap")


def _the_decision(report: Report) -> dict[str, Any]:
    decisions = report.states["end"]["decisions"]
    report.expect(len(decisions) == 1, "there is not exactly one decision")
    decision = decisions[0] if decisions else {"outcome": None, "rule": None, "semantics": None, "limitations": None}
    report.expect(decision["semantics"] == "5.0.0", "the decision is not one of 5.0.0")
    return decision


def complete_run_evidence(stack: Stack, report: Report) -> None:
    complete(stack, report, RUN_EVIDENCE_POLICY)
    report.expect(_the_decision(report)["outcome"] == "allowed", "a complete run is not allowed under 5.0.0")


def event_missing_run_evidence(stack: Stack, report: Report) -> None:
    event_missing(stack, report, RUN_EVIDENCE_POLICY)
    decision = _the_decision(report)
    report.expect(
        (decision["outcome"], decision["rule"]) == ("inconclusive", "run_evidence_incomplete"),
        "the hole does not decide",
    )
    case_id = shop_cases()[FAULT_CASE]["case_id"]
    report.expect(any(case_id in line for line in decision["limitations"] or ()), "the decision does not name the case")


def own_agent_type(stack: Stack, report: Report) -> None:
    state, cases = _exported(
        stack, report, LISTED_METRICS, "cases-own-type.json", with_every_answer_text, policy=RUN_EVIDENCE_POLICY,
        agent_type=OWN_TYPE, covers=("tool_execution_correctness",),
    )
    _decided_by_the_file(report, state, cases)
    decision = _the_decision(report)
    report.expect(
        any("expected_actions" in line and "itself" in line for line in decision["limitations"] or ()),
        "the decision does not say that expected_actions rests on claimed events",
    )
    with stack.session() as session:
        plan = session.scalar(select(PersistedEvaluationPlan))
        report.notes["plan"] = {
            "agent type": plan.agent_type, "strategy": f"{plan.strategy_name} {plan.strategy_version}",
            "metrics": {item["requirement_type"]: item["required_metrics"] for item in plan.plan_payload["requirements"]},
        }
    report.expect(report.notes["plan"]["strategy"] == "capability_profile 1.0.0", "the profile did not make the plan")
    report.expect(report.notes["plan"]["agent type"] == OWN_TYPE, "the agent has another type")


def write_handling_missing(stack: Stack, report: Report) -> None:
    _agent, url = stack.start_agent()
    with FaultProxy(url, unchanged) as proxy:
        prepared = Prepared(stack, proxy.url, write_handling=None)
        status, answer = prepared.trigger()
        report.notes["trigger answer"] = f"{status} {answer.get('detail')}"
        at_trigger = report.states["refused at the trigger"] = prepared.snapshot()
        with stack.session() as session:
            for version_id in (prepared.baseline, prepared.candidate):
                add_profile(session, version_id, number="2", write_handling="ISOLATED_COPY")
        execution_id = prepared.job()
        with stack.session() as session:
            add_profile(session, prepared.candidate, number="3", write_handling=None)
        stack.start_worker(proxy.url)
        prepared.finished(execution_id)
        state = report.states["refused in the worker"] = prepared.snapshot(execution_id)
        report.notes["agent requests"] = proxy.requests
    report.expect(status == 409 and at_trigger["jobs"] == [], "the trigger started a job")
    _no_decision(report, state, 1)
    report.expect(report.notes["agent requests"] == 0 and state["runs"] == {}, "the agent was called")
    report.expect(state["gaps"] == {
        "EVALUATION_REFUSED WRITE_HANDLING_MISSING execution": 1,
        "EVALUATION_REFUSED WRITE_HANDLING_MISSING trigger": 1,
    }, "the ledger does not hold the two refusals")


SCENARIOS: dict[str, tuple[str, Callable[[Stack, Report], None]]] = {
    "complete": ("Complete run", complete),
    "exported_cases": ("The 22 exported cases, unchanged", exported_cases),
    "exported_cases_with_answers": (
        "The 22 exported cases with the scripted answers as expected answers", exported_cases_with_answers,
    ),
    "exported_cases_listed_metrics": (
        "The 22 exported cases, unchanged, without exact_match in the list", exported_cases_listed_metrics,
    ),
    "exported_cases_all_declared": (
        "The same, with an answer_text added where the file has none", exported_cases_all_declared,
    ),
    "exported_cases_one_undeclared": (
        "The same, with the answer_text of one case removed", exported_cases_one_undeclared,
    ),
    "agent_stopped": ("Agent stopped during the job", agent_stopped),
    "agent_slow": ("Agent slower than the timeout for one case", agent_slow),
    "worker_killed": ("Worker killed while a request was open", worker_killed),
    "events_refused": ("Agent sends an event without its content", events_refused),
    "event_missing": ("Agent leaves out one event", event_missing),
    "http_401_every_call": ("Agent answers every call with HTTP 401", http_401_every_call),
    "http_500_once": ("Agent answers HTTP 500 once, then the normal answer", http_500_once),
    "connection_closes_mid_answer": (
        "Agent closes the connection in the middle of one answer", connection_closes_mid_answer,
    ),
    "body_not_json": ("Agent answers one case with a body that is not JSON", body_not_json),
    "step_limit_then_answer": (
        "Agent claims the step limit once, then has the right answer", step_limit_then_answer,
    ),
    "claimed_model_unavailable_without_support": (
        "Agent claims MODEL_UNAVAILABLE without supporting events", claimed_model_unavailable_without_support,
    ),
    "unknown_claimed_stop_code": ("Agent claims an unknown stop code", unknown_claimed_stop_code),
    "complete_run_evidence": ("Complete run under decision rules 5.0.0", complete_run_evidence),
    "event_missing_run_evidence": ("Agent leaves out one event, under decision rules 5.0.0", event_missing_run_evidence),
    "own_agent_type": ("Shop agent under its own type, planned from its profile, under 5.0.0", own_agent_type),
    "write_handling_missing": ("Profile names WRITE tools without write handling", write_handling_missing),
}


def run_scenario(name: str, stack: Stack) -> Report:
    title, scenario = SCENARIOS[name]
    report = Report(name, title)
    try:
        scenario(stack, report)
    except Exception as error:
        report.problems.append(f"{type(error).__name__}: {error}")
    finally:
        stack.close()
    for label, state in report.states.items():
        report.expect(not allowed_without_data(state, report.expected_measurements), f"ALLOWED with missing data: {label}")
    return report
