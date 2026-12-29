from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.domain import EvaluationStatus, measurement_status
from ai_eval_platform.evaluation.metric_semantics import EVENTS_READ_BY_METRIC
from ai_eval_platform.evaluation.service import CaseVerdict, case_verdict
from ai_eval_platform.planning.capability_profile import profile_capability_gaps
from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.policy.engine import RunEvidence, describe_affected_runs
from ai_eval_platform.schemas.events.common import EvidenceBasis
from ai_eval_platform.storage.completeness import Completeness, assess_completeness
from ai_eval_platform.storage.models import AgentVersion, EvaluationCase, Event, Run
from ai_eval_platform.storage.repositories import EvaluationResultRepository, EvaluationRunRepository

from .profile_comparison import candidate_profile, compare_profiles, profile_limitations

CONTEXT_KEY = "run_evidence"
DETAILS_KEY = "run_evidence"
LIMITATIONS_KEY = "limitations"
EVIDENCE_VERSION = "run-evidence/1"
CANDIDATE = "candidate"
BASELINE = "baseline"
LAST_NUMBER_NOT_REPORTED = "LAST_NUMBER_NOT_REPORTED"
NOT_ASSESSED = "NOT_ASSESSED"


def _completeness_of(session: Session, run: Run | None) -> tuple[str, list[str]]:
    if run is None or run.completeness is None:
        return Completeness.UNKNOWN.value, [NOT_ASSESSED]
    if run.completeness == Completeness.UNKNOWN.value:
        return run.completeness, [LAST_NUMBER_NOT_REPORTED]
    if run.completeness == Completeness.COMPLETE.value:
        return run.completeness, []
    events = session.scalars(select(Event).where(Event.run_id == run.run_id))
    assessed = assess_completeness(events, refused_by_limit=run.events_refused_by_limit)
    return run.completeness, sorted(assessed.causes)


def _observed_event_types(session: Session, run_ids: Iterable[str]) -> dict[str, set[str]]:
    wanted = sorted(set().union(*EVENTS_READ_BY_METRIC.values()))
    rows = session.execute(
        select(Event.run_id, Event.event_type)
        .where(
            Event.run_id.in_(sorted(set(run_ids))),
            Event.event_type.in_(wanted),
            Event.evidence_basis == EvidenceBasis.OBSERVED.value,
            Event.registration.is_(None),
        )
        .distinct()
    )
    observed: dict[str, set[str]] = defaultdict(set)
    for run_id, event_type in rows:
        observed[run_id].add(event_type)
    return observed


def _version_name(session: Session, agent_version_id: str) -> str:
    row = session.get(AgentVersion, agent_version_id)
    return agent_version_id if row is None else str(row.version)


def assemble_run_evidence(
    session: Session, *, plan: EvaluationPlan, evaluation_run_ids: Iterable[str]
) -> dict[str, Any]:
    roles = [(CANDIDATE, plan.to_agent_version_id)]
    if plan.from_agent_version_id is not None:
        roles.append((BASELINE, plan.from_agent_version_id))

    evaluation_runs = [
        row
        for row in map(EvaluationRunRepository(session).get, sorted(set(evaluation_run_ids)))
        if row is not None
    ]
    results = EvaluationResultRepository(session)
    versions: list[dict[str, Any]] = []
    affected: list[dict[str, Any]] = []
    measured: dict[str, set[str]] = defaultdict(set)

    for role, agent_version_id in roles:
        name = _version_name(session, agent_version_id)
        counts = {"incomplete_runs": 0, "unknown_runs": 0, "measured_passes": 0, "counted_passes": 0}
        total = 0
        for evaluation_run in evaluation_runs:
            if evaluation_run.agent_version_id != agent_version_id:
                continue
            groups: dict[tuple[str | None, str], list[Any]] = defaultdict(list)
            for row in results.list_for_run(evaluation_run.evaluation_run_id):
                groups[(row.case_id, row.run_id)].append(row)
                if row.metric_name and measurement_status(row.metrics) is EvaluationStatus.SUCCESS:
                    measured[row.metric_name].add(row.run_id)
            total += len(groups)
            for (case_id, run_id), rows in groups.items():
                completeness, causes = _completeness_of(session, session.get(Run, run_id))
                whole = completeness == Completeness.COMPLETE.value
                passed = case_verdict(rows) is CaseVerdict.PASSED
                counts["measured_passes"] += passed
                counts["counted_passes"] += passed and whole
                if whole:
                    continue
                counts["unknown_runs" if completeness == Completeness.UNKNOWN.value else "incomplete_runs"] += 1
                case = session.get(EvaluationCase, case_id) if case_id is not None else None
                affected.append(
                    {
                        "role": role,
                        "agent_version_id": agent_version_id,
                        "version": name,
                        "dataset_version_id": evaluation_run.dataset_version_id,
                        "case_id": case_id,
                        "external_case_id": case.external_case_id if case is not None else None,
                        "run_id": run_id,
                        "completeness": completeness,
                        "causes": causes,
                    }
                )
        versions.append(
            {"role": role, "agent_version_id": agent_version_id, "version": name, "total_runs": total, **counts}
        )

    affected.sort(
        key=lambda item: (item["role"] != CANDIDATE, item["dataset_version_id"] or "", item["case_id"] or "", item["run_id"])
    )
    profile = candidate_profile(session, plan)
    return {
        "version": EVIDENCE_VERSION,
        "versions": versions,
        "affected": affected,
        "claimed_metrics": _claimed_metrics(session, measured),
        "capability_gaps": [] if profile is None else profile_capability_gaps(profile),
        "profile_comparison": compare_profiles(session, plan),
    }


def _claimed_metrics(session: Session, measured: Mapping[str, set[str]]) -> list[dict[str, Any]]:
    reading = {name: runs for name, runs in measured.items() if EVENTS_READ_BY_METRIC.get(name)}
    observed = _observed_event_types(session, set().union(*reading.values())) if reading else {}
    claimed = []
    for name in sorted(reading):
        without = sum(1 for run_id in reading[name] if not observed.get(run_id, set()) & EVENTS_READ_BY_METRIC[name])
        if without:
            claimed.append({"metric_name": name, "claimed_runs": without, "runs": len(reading[name])})
    return claimed


def policy_run_evidence(report: Mapping[str, Any]) -> RunEvidence:
    comparison = report["profile_comparison"]
    return RunEvidence.model_validate(
        {
            "versions": report["versions"],
            "affected": report["affected"],
            "profiles": None
            if comparison["candidate"] is None
            else {
                "unknown_capabilities": comparison["unknown_capabilities"],
                "removed_checks": comparison["removed_checks"] or [],
            },
        }
    )


def limitations(report: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    evidence = policy_run_evidence(report)
    if evidence.affected:
        lines.append(
            "Runs that are not proven complete: "
            + describe_affected_runs(evidence.affected)
            + ". A pass in such a run does not count; a failure does."
        )
    for key, label in (("incomplete_runs", "Incomplete or contradictory"), ("unknown_runs", "Unknown")):
        shares = [(getattr(item, key), item.total_runs) for item in evidence.versions]
        if len(shares) == 2 and shares[0][0] * shares[1][1] != shares[1][0] * shares[0][1]:
            lines.append(
                f"{label} runs differ between the versions: "
                + ", ".join(
                    f"{item.role} {item.version} {getattr(item, key)} of {item.total_runs}" for item in evidence.versions
                )
                + "."
            )
    claimed = report["claimed_metrics"]
    if claimed:
        lines.append(
            "These metrics rest on events the agent reported about itself, which nobody else observed: "
            + ", ".join(f"{item['metric_name']} ({item['claimed_runs']} of {item['runs']} runs)" for item in claimed)
            + "."
        )
    lines.extend(str(item["message"]) for item in report["capability_gaps"])
    lines.extend(profile_limitations(report["profile_comparison"]))
    return lines


def run_evidence_details(report: Mapping[str, Any]) -> dict[str, Any]:
    return {DETAILS_KEY: dict(report), LIMITATIONS_KEY: limitations(report)}


__all__ = [
    "CONTEXT_KEY",
    "DETAILS_KEY",
    "LIMITATIONS_KEY",
    "assemble_run_evidence",
    "limitations",
    "policy_run_evidence",
    "run_evidence_details",
]
