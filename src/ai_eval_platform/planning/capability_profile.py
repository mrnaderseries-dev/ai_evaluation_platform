from __future__ import annotations

from typing import Any

from ai_eval_platform.schemas.agent_profile import AgentProfile, CapabilityState, StoredAgentProfile, ToolEffect

from .domain import AgentDescriptor, ChangeDescription, EvaluationRequirement, make_reason_ref

STRATEGY_NAME = "capability_profile"
STRATEGY_VERSION = "1.0.0"
GAPS_KEY = "capability_gaps"
PROFILE_KEY = "agent_profile"
UNKNOWN_CODE = "CAPABILITY_UNKNOWN"
NOT_MEASURED_CODE = "CAPABILITY_NOT_MEASURED"
NOT_MEASURED = frozenset({"planning", "memory", "multi_turn", "multi_agent"})

_ANSWER = (("answer_correctness", frozenset[str](), ("exact_match",)),)
_TOOL_WRITES = (("tool_execution_correctness", frozenset({"tool_use"}), ("expected_actions",)),)
_TOOL_READS = (("tool_selection", frozenset({"tool_use"}), ("tool_usage",)),)
_RETRIEVAL = (
    ("retrieval_recall", frozenset({"retrieval"}), ("retrieval",)),
    ("groundedness", frozenset({"grounding"}), ("groundedness", "citation")),
)


class CapabilityProfileStrategy:
    def __init__(self, stored: StoredAgentProfile) -> None:
        self._stored = stored

    @property
    def name(self) -> str:
        return STRATEGY_NAME

    @property
    def version(self) -> str:
        return STRATEGY_VERSION

    @property
    def identity(self) -> dict[str, str]:
        return {
            "profile_version": self._stored.profile.profile_version,
            "content_hash": self._stored.content_hash,
        }

    def requirements_for_changes(
        self, agent: AgentDescriptor, changes: ChangeDescription
    ) -> tuple[EvaluationRequirement, ...]:
        return ()

    def baseline_requirements(self, agent: AgentDescriptor) -> tuple[EvaluationRequirement, ...]:
        return tuple(
            EvaluationRequirement(
                requirement_id=f"{agent.agent_type}.{requirement_type}",
                requirement_type=requirement_type,
                priority="medium",
                reason_refs=(make_reason_ref("baseline", self.name),),
                required_capabilities=capabilities,
                required_metrics=metrics,
            )
            for requirement_type, capabilities, metrics in selected_checks(self._stored.profile)
        )

    def capability_gaps(self) -> list[dict[str, Any]]:
        return profile_capability_gaps(self._stored.profile)


def profile_capability_gaps(profile: AgentProfile) -> list[dict[str, Any]]:
    gaps = []
    for name, state in _states(profile).items():
        if state is CapabilityState.UNKNOWN:
            code = UNKNOWN_CODE
            message = f"The agent profile says UNKNOWN for '{name}', so it is not known whether a check is missing."
        elif state is CapabilityState.YES and name in NOT_MEASURED:
            code = NOT_MEASURED_CODE
            message = f"The agent profile declares '{name}', but no evaluator measures it."
        else:
            continue
        gaps.append({"capability": name, "state": state.value, "code": f"{code}.{name}", "message": message})
    return gaps


def selected_checks(profile: AgentProfile) -> tuple[tuple[str, frozenset[str], tuple[str, ...]], ...]:
    states = _states(profile)
    selected = _ANSWER
    if states["tools"] is CapabilityState.YES:
        effects = {tool.effect for tool in profile.tools}
        selected += _TOOL_READS if effects == {ToolEffect.READ} else _TOOL_WRITES
    if states["retrieval"] is CapabilityState.YES:
        selected += _RETRIEVAL
    return selected


def measured_capabilities_unknown(profile: AgentProfile) -> tuple[str, ...]:
    return tuple(
        name
        for name, state in _states(profile).items()
        if state is CapabilityState.UNKNOWN and name not in NOT_MEASURED
    )


def _states(profile: AgentProfile) -> dict[str, CapabilityState]:
    states = {name: getattr(profile.capabilities, name) for name in type(profile.capabilities).model_fields}
    if profile.tools:
        states["tools"] = CapabilityState.YES
    return states


__all__ = [
    "GAPS_KEY",
    "PROFILE_KEY",
    "CapabilityProfileStrategy",
    "measured_capabilities_unknown",
    "profile_capability_gaps",
    "selected_checks",
]
