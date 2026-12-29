from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.planning.capability_profile import (
    PROFILE_KEY,
    measured_capabilities_unknown,
    selected_checks,
)
from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.policy.engine import PROFILE_CHECK_CAPABILITIES
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import AgentProfileRepository, profile_content_hash

from .matrix import CompletionBarrierError

COMPARED = "COMPARED"
UNKNOWN = "UNKNOWN"
NO_BASELINE_VERSION = "NO_BASELINE_VERSION"
PLANNED_PROFILE_REQUIREMENT = "run_evidence.planned_profile"


def candidate_profile(session: Session, plan: EvaluationPlan) -> AgentProfile | None:
    planned = plan.metadata.get(PROFILE_KEY)
    if planned is None:
        return _latest(session, plan.to_agent_version_id)
    profile = AgentProfileRepository(session).get(plan.to_agent_version_id, planned["profile_version"])
    if profile is None or profile_content_hash(profile) != planned["content_hash"]:
        raise CompletionBarrierError((PLANNED_PROFILE_REQUIREMENT,))
    return profile


def _latest(session: Session, agent_version_id: str) -> AgentProfile | None:
    stored = AgentProfileRepository(session).latest(agent_version_id)
    return None if stored is None else stored.profile


def _identity(agent_version_id: str | None, profile: AgentProfile | None) -> dict[str, str] | None:
    if agent_version_id is None or profile is None:
        return None
    return {
        "agent_version_id": agent_version_id,
        "profile_version": profile.profile_version,
        "content_hash": profile_content_hash(profile),
    }


def _changed_fields(baseline: Any, candidate: Any) -> list[dict[str, Any]]:
    before, after = baseline.model_dump(mode="json"), candidate.model_dump(mode="json")
    return [
        {"name": name, "baseline": before[name], "candidate": after[name]}
        for name in before
        if before[name] != after[name]
    ]


def _changes(baseline: AgentProfile, candidate: AgentProfile) -> dict[str, list[dict[str, Any]]]:
    before = {tool.name: tool.effect.value for tool in baseline.tools}
    after = {tool.name: tool.effect.value for tool in candidate.tools}
    return {
        "capabilities": _changed_fields(baseline.capabilities, candidate.capabilities),
        "tools_added": [{"name": name, "effect": after[name]} for name in sorted(set(after) - set(before))],
        "tools_removed": [{"name": name, "effect": before[name]} for name in sorted(set(before) - set(after))],
        "tool_effects": [
            {"name": name, "baseline": before[name], "candidate": after[name]}
            for name in sorted(set(before) & set(after))
            if before[name] != after[name]
        ],
        "limits": _changed_fields(baseline.limits, candidate.limits),
    }


def _removed_checks(baseline: AgentProfile, candidate: AgentProfile) -> list[dict[str, Any]]:
    kept = {name for name, _capabilities, _metrics in selected_checks(candidate)}
    return [
        {"check": name, "metrics": list(metrics)}
        for name, _capabilities, metrics in selected_checks(baseline)
        if name not in kept
    ]


def compare_profiles(session: Session, plan: EvaluationPlan) -> dict[str, Any]:
    candidate = candidate_profile(session, plan)
    baseline_id = plan.from_agent_version_id
    baseline = None if baseline_id is None else _latest(session, baseline_id)
    without = ["candidate"] if candidate is None else []
    if baseline_id is not None and baseline is None:
        without.append("baseline")
    if baseline_id is None:
        status = NO_BASELINE_VERSION
    else:
        status = UNKNOWN if without else COMPARED
    whole = status == COMPARED
    return {
        "status": status,
        "candidate": _identity(plan.to_agent_version_id, candidate),
        "baseline": _identity(baseline_id, baseline),
        "versions_without_profile": without,
        "unknown_capabilities": list(
            PROFILE_CHECK_CAPABILITIES if candidate is None else measured_capabilities_unknown(candidate)
        ),
        "changes": _changes(baseline, candidate) if whole else None,
        "removed_checks": _removed_checks(baseline, candidate) if whole else None,
    }


def _shown(value: Any) -> str:
    return "not set" if value is None else str(value)


def _moves(items: list[dict[str, Any]]) -> str:
    return ", ".join(f"{item['name']} {_shown(item['baseline'])} to {_shown(item['candidate'])}" for item in items)


def _named(items: list[dict[str, Any]]) -> str:
    return ", ".join(f"{item['name']} ({item['effect']})" for item in items)


def profile_limitations(comparison: Mapping[str, Any]) -> list[str]:
    lines = []
    if comparison["candidate"] is None:
        lines.append(
            f"The candidate has no stored agent profile, so {' and '.join(PROFILE_CHECK_CAPABILITIES)} count as UNKNOWN."
        )
    if comparison["status"] == UNKNOWN:
        lines.append(
            "What changed in the agent profile between the versions is unknown, because there is no stored profile for: "
            + ", ".join(comparison["versions_without_profile"])
            + "."
        )
    if comparison["status"] != COMPARED:
        return lines
    changes = comparison["changes"]
    parts = [
        f"{label}: {describe(changes[key])}"
        for key, label, describe in (
            ("capabilities", "capabilities", _moves),
            ("tools_added", "added tools", _named),
            ("tools_removed", "removed tools", _named),
            ("tool_effects", "tool effects", _moves),
            ("limits", "limits", _moves),
        )
        if changes[key]
    ]
    if parts:
        lines.append("The agent profile changed from the baseline to the candidate. " + "; ".join(parts) + ".")
    if comparison["removed_checks"]:
        lines.append(
            "Checks that the baseline profile selects and that are no longer selected by the candidate profile: "
            + ", ".join(f"{item['check']} ({', '.join(item['metrics'])})" for item in comparison["removed_checks"])
            + "."
        )
    return lines


__all__ = [
    "COMPARED",
    "NO_BASELINE_VERSION",
    "UNKNOWN",
    "candidate_profile",
    "compare_profiles",
    "profile_limitations",
]
