
from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Mapping, Protocol, runtime_checkable

from .domain import (
    AgentDescriptor,
    ChangeDescription,
    ComponentChange,
    EvaluationRequirement,
    RiskLevel,
    make_reason_ref,
)


@runtime_checkable
class AgentTypeStrategy(Protocol):
    """Extension point for agent-type-specific planning."""

    @property
    def supported_agent_types(self) -> frozenset[str]:
        """Canonical agent types handled by this strategy."""
        ...

    @property
    def name(self) -> str:
        """Stable strategy name."""
        ...

    @property
    def version(self) -> str:
        """Version recorded on generated plans."""
        ...

    def requirements_for_changes(
        self,
        agent: AgentDescriptor,
        changes: ChangeDescription,
    ) -> Sequence[EvaluationRequirement]:
        """Derive evaluation requirements from confirmed changes."""
        ...

    def baseline_requirements(
        self,
        agent: AgentDescriptor,
    ) -> Sequence[EvaluationRequirement]:
        """Return requirements that apply without change evidence."""
        ...


class DuplicateAgentTypeError(ValueError):
    """Raised when multiple strategies claim the same agent type."""


class UnsupportedAgentTypeError(LookupError):
    """Raised when no strategy is registered for an agent type."""


def no_strategy_and_no_profile(agent_type: str, agent_version_id: str) -> str:
    return (
        f"Agent type '{agent_type}' has no planning strategy and agent version "
        f"'{agent_version_id}' has no stored profile, so nothing says which "
        "checks it needs. Store a profile for this version and trigger again."
    )


class InvalidStrategyError(ValueError):
    """Raised when a strategy violates the registry contract."""


class StrategyRegistry:
    """Registry mapping each canonical agent type to one strategy."""

    def __init__(
        self,
        strategies: Iterable[AgentTypeStrategy] = (),
    ) -> None:
        self._strategies: dict[str, AgentTypeStrategy] = {}

        for strategy in strategies:
            self.register(strategy)

    @staticmethod
    def _normalize_agent_type(agent_type: str) -> str:
        if not isinstance(agent_type, str):
            raise ValueError("Agent type must be a string.")

        normalized = agent_type.strip().lower()

        if not normalized:
            raise ValueError("Agent type must not be empty.")

        return normalized

    def register(self, strategy: AgentTypeStrategy) -> None:
        """Register a strategy for all agent types it supports."""
        try:
            agent_types = strategy.supported_agent_types
        except AttributeError as exc:
            raise InvalidStrategyError(
                "Strategy must define supported_agent_types."
            ) from exc

        if not isinstance(agent_types, frozenset) or not agent_types:
            raise InvalidStrategyError(
                "supported_agent_types must be a non-empty frozenset."
            )

        for method_name in (
            "requirements_for_changes",
            "baseline_requirements",
        ):
            if not callable(getattr(strategy, method_name, None)):
                raise InvalidStrategyError(
                    f"Strategy must implement {method_name}()."
                )

        normalized_types = {
            self._normalize_agent_type(agent_type)
            for agent_type in agent_types
        }

        if len(normalized_types) != len(agent_types):
            raise InvalidStrategyError(
                "Strategy declares duplicate agent types after normalization."
            )

        duplicates = normalized_types.intersection(self._strategies)

        if duplicates:
            names = ", ".join(sorted(duplicates))
            raise DuplicateAgentTypeError(
                f"Agent types already registered: {names}"
            )

        for agent_type in normalized_types:
            self._strategies[agent_type] = strategy

    def get(self, agent_type: str) -> AgentTypeStrategy:
        """Return the registered strategy for an agent type."""
        normalized = self._normalize_agent_type(agent_type)

        try:
            return self._strategies[normalized]
        except KeyError as exc:
            raise UnsupportedAgentTypeError(
                f"No strategy registered for agent type '{normalized}'."
            ) from exc

    def supports(self, agent_type: str) -> bool:
        """Return whether a strategy is registered for this agent type."""
        normalized = self._normalize_agent_type(agent_type)
        return normalized in self._strategies

    @property
    def registered_agent_types(self) -> frozenset[str]:
        """Return every registered agent type."""
        return frozenset(self._strategies)

    def all(self) -> tuple[AgentTypeStrategy, ...]:
        """Return registered strategies in deterministic order."""
        return tuple(
            self._strategies[agent_type]
            for agent_type in sorted(self._strategies)
        )


# ------------------------------------

AGENTIC_RAG_CHANGE_REQUIREMENTS: Mapping[str, tuple[str, ...]] = {
    "embedding": (
        "retrieval_recall",
        "semantic_matching",
        "latency",
    ),
    "chunking": (
        "context_coverage",
        "retrieval_quality",
        "groundedness",
    ),
    "retriever": (
        "retrieval_recall",
        "ranking_quality",
        "retrieval_latency",
    ),
    "vector_store": (
        "retrieval_correctness",
        "availability",
        "retrieval_latency",
    ),
    "prompt": (
        "answer_correctness",
        "groundedness",
        "abstention",
    ),
    "model": (
        "answer_quality",
        "groundedness",
        "latency",
        "token_cost",
    ),
    "code": (
        "answer_correctness",
        "groundedness",
    ),
    "context": (
        "context_coverage",
        "groundedness",
    ),
}

AGENTIC_RAG_REQUIREMENT_CAPABILITIES: Mapping[
    str, frozenset[str]
] = {
    "retrieval_recall": frozenset({"retrieval"}),
    "retrieval_quality": frozenset({"retrieval"}),
    "retrieval_correctness": frozenset({"retrieval"}),
    "retrieval_latency": frozenset({"retrieval"}),
    "ranking_quality": frozenset({"retrieval"}),
    "semantic_matching": frozenset({"retrieval"}),
    "context_coverage": frozenset({"retrieval"}),
    "groundedness": frozenset({"grounding"}),
    "answer_correctness": frozenset(),
    "answer_quality": frozenset(),
    "abstention": frozenset(),
    "latency": frozenset(),
    "token_cost": frozenset(),
    "availability": frozenset(),
}

# Metric names here MUST be producible by an evaluator: they are copied into
# the Expected Evaluation Matrix as ``required_metric_names`` and used by the
# dataset matcher as an eligibility constraint. Only names in
# ``ai_eval_platform.evaluation.metrics.RESOLVABLE_METRIC_NAMES`` qualify.
#
# A requirement type with no measuring evaluator declares an empty tuple. That
# is an explicit, auditable "nothing measures this yet" rather than a name no
# run could ever satisfy; ``tests/planning/test_metric_alignment.py`` enforces
# the invariant, and ``metrice.md`` records what was trimmed and why.
AGENTIC_RAG_REQUIREMENT_METRICS: Mapping[
    str, tuple[str, ...]
] = {
    "retrieval_recall": ("retrieval",),
    "retrieval_quality": (),
    "retrieval_correctness": (),
    "retrieval_latency": ("latency",),
    "ranking_quality": (),
    "semantic_matching": ("semantic_similarity",),
    "context_coverage": (),
    "groundedness": ("groundedness", "citation"),
    "answer_correctness": ("exact_match",),
    "answer_quality": (),
    "abstention": (),
    "latency": ("latency",),
    "token_cost": (),
    "availability": (),
}


class AgenticRAGStrategy:
    """Generate evaluation requirements for agentic RAG agents."""

    def __init__(
        self,
        *,
        name: str = "agentic_rag",
        version: str = "1.0.0",
    ) -> None:
        self._name = name
        self._version = version

    @property
    def supported_agent_types(self) -> frozenset[str]:
        return frozenset({"agentic_rag"})

    @property
    def name(self) -> str:
        return self._name

    @property
    def version(self) -> str:
        return self._version

    def requirements_for_changes(
        self,
        agent: AgentDescriptor,
        changes: ChangeDescription,
    ) -> tuple[EvaluationRequirement, ...]:
        requirements: dict[str, EvaluationRequirement] = {}

        for change in changes.changes:
            if change.change_type == "unknown":
                continue

            candidates = AGENTIC_RAG_CHANGE_REQUIREMENTS.get(
                change.change_type,
                (),
            )

            for requirement_type in candidates:
                if not self._is_applicable(agent, requirement_type):
                    continue

                requirement_id = self._requirement_id(requirement_type)
                reason_ref = make_reason_ref(
                    "change",
                    changes.change_id,
                )
                priority = self._priority(change)

                existing = requirements.get(requirement_id)

                if existing is None:
                    requirements[requirement_id] = (
                        EvaluationRequirement(
                            requirement_id=requirement_id,
                            requirement_type=requirement_type,
                            priority=priority,
                            reason_refs=(reason_ref,),
                            required_capabilities=(
                                AGENTIC_RAG_REQUIREMENT_CAPABILITIES.get(
                                    requirement_type,
                                    frozenset(),
                                )
                            ),
                            required_metrics=(
                                AGENTIC_RAG_REQUIREMENT_METRICS.get(
                                    requirement_type,
                                    (),
                                )
                            ),
                        )
                    )
                    continue

                requirements[requirement_id] = existing.model_copy(
                    update={
                        "reason_refs": tuple(
                            sorted(
                                set(existing.reason_refs) | {reason_ref}
                            )
                        ),
                        "priority": self._highest_priority(
                            existing.priority,
                            priority,
                        ),
                    }
                )

        return tuple(
            requirements[key]
            for key in sorted(requirements)
        )

    def baseline_requirements(
        self,
        agent: AgentDescriptor,
    ) -> tuple[EvaluationRequirement, ...]:
        candidates = (
            "answer_correctness",
            "groundedness",
            "retrieval_recall",
        )

        requirements: list[EvaluationRequirement] = []

        for requirement_type in candidates:
            if not self._is_applicable(agent, requirement_type):
                continue

            requirements.append(
                EvaluationRequirement(
                    requirement_id=self._requirement_id(
                        requirement_type
                    ),
                    requirement_type=requirement_type,
                    priority="medium",
                    reason_refs=(
                        make_reason_ref("baseline", self._name),
                    ),
                    required_capabilities=(
                        AGENTIC_RAG_REQUIREMENT_CAPABILITIES.get(
                            requirement_type,
                            frozenset(),
                        )
                    ),
                    required_metrics=(
                        AGENTIC_RAG_REQUIREMENT_METRICS.get(
                            requirement_type,
                            (),
                        )
                    ),
                )
            )

        return tuple(
            sorted(
                requirements,
                key=lambda item: item.requirement_id,
            )
        )

    @staticmethod
    def _requirement_id(requirement_type: str) -> str:
        return f"agentic_rag.{requirement_type}"

    @staticmethod
    def _is_applicable(
        agent: AgentDescriptor,
        requirement_type: str,
    ) -> bool:
        required = AGENTIC_RAG_REQUIREMENT_CAPABILITIES.get(
            requirement_type,
            frozenset(),
        )
        return required.issubset(agent.capabilities)

    @staticmethod
    def _priority(change: ComponentChange) -> RiskLevel:
        if change.confidence is None:
            return "medium"
        if change.confidence >= 0.9:
            return "high"
        if change.confidence >= 0.6:
            return "medium"
        return "low"

    @staticmethod
    def _highest_priority(
        first: RiskLevel,
        second: RiskLevel,
    ) -> RiskLevel:
        rank: Mapping[RiskLevel, int] = {
            "critical": 3,
            "high": 2,
            "medium": 1,
            "low": 0,
        }
        return first if rank[first] >= rank[second] else second




MULTI_STEP_TOOL_CHANGE_REQUIREMENTS: Mapping[
    str, tuple[str, ...]
] = {
    "prompt": (
        "task_decomposition",
        "instruction_following",
        "final_answer_correctness",
    ),
    "model": (
        "task_decomposition",
        "tool_selection",
        "tool_argument_correctness",
        "final_answer_correctness",
    ),
    "tool": (
        "tool_selection",
        "tool_argument_correctness",
        "tool_execution_correctness",
        "tool_safety",
        "multi_step_execution",
    ),
    "code": (
        "tool_execution_correctness",
        "multi_step_execution",
        "failure_recovery",
    ),
    "context": (
        "state_management",
        "context_preservation",
        "final_answer_correctness",
    ),
    "policy": (
        "tool_safety",
        "instruction_following",
    ),
    "dependency": (
        "tool_execution_correctness",
        "failure_recovery",
    ),
    "configuration": (
        "tool_selection",
        "tool_execution_correctness",
        "state_management",
    ),
}

MULTI_STEP_TOOL_REQUIREMENT_CAPABILITIES: Mapping[
    str, frozenset[str]
] = {
    "task_decomposition": frozenset({"planning"}),
    "instruction_following": frozenset(),
    "final_answer_correctness": frozenset(),
    "tool_selection": frozenset({"tool_use"}),
    "tool_argument_correctness": frozenset({"tool_use"}),
    "tool_execution_correctness": frozenset({"tool_use"}),
    "tool_safety": frozenset({"tool_use"}),
    "multi_step_execution": frozenset({"planning", "tool_use"}),
    "state_management": frozenset({"state_management"}),
    "failure_recovery": frozenset({"tool_use"}),
    "context_preservation": frozenset({"memory"}),
}

# Same rule as AGENTIC_RAG_REQUIREMENT_METRICS: only metric names an
# evaluator can emit. Most multi-step measurements (argument validity, safety,
# state, recovery) have no evaluator yet, so they declare an empty tuple.
MULTI_STEP_TOOL_REQUIREMENT_METRICS: Mapping[
    str, tuple[str, ...]
] = {
    "task_decomposition": (),
    "instruction_following": (),
    "final_answer_correctness": ("exact_match",),
    "tool_selection": ("tool_usage",),
    "tool_argument_correctness": (),
    "tool_execution_correctness": (),
    "tool_safety": (),
    "multi_step_execution": (),
    "state_management": (),
    "failure_recovery": (),
    "context_preservation": (),
}


class MultiStepToolAgentStrategy:
    

    def __init__(
        self,
        *,
        name: str = "multi_step_tool_agent",
        version: str = "1.0.0",
    ) -> None:
        self._name = name
        self._version = version

    @property
    def supported_agent_types(self) -> frozenset[str]:
        return frozenset({"multi_step_tool_agent"})

    @property
    def name(self) -> str:
        return self._name

    @property
    def version(self) -> str:
        return self._version

    def requirements_for_changes(
        self,
        agent: AgentDescriptor,
        changes: ChangeDescription,
    ) -> tuple[EvaluationRequirement, ...]:
        requirements: dict[str, EvaluationRequirement] = {}
        reason_ref = make_reason_ref("change", changes.change_id)

        for change in changes.changes:
            if change.change_type == "unknown":
                continue

            candidates = MULTI_STEP_TOOL_CHANGE_REQUIREMENTS.get(
                change.change_type,
                (),
            )

            for requirement_type in candidates:
                required_capabilities = (
                    MULTI_STEP_TOOL_REQUIREMENT_CAPABILITIES[
                        requirement_type
                    ]
                )

                if not self._is_applicable(
                    agent,
                    required_capabilities,
                ):
                    continue

                requirement_id = self._requirement_id(requirement_type)
                priority = self._priority(change)
                existing = requirements.get(requirement_id)

                if existing is None:
                    requirements[requirement_id] = (
                        EvaluationRequirement(
                            requirement_id=requirement_id,
                            requirement_type=requirement_type,
                            priority=priority,
                            reason_refs=(reason_ref,),
                            required_capabilities=required_capabilities,
                            required_metrics=(
                                MULTI_STEP_TOOL_REQUIREMENT_METRICS[
                                    requirement_type
                                ]
                            ),
                        )
                    )
                    continue

                requirements[requirement_id] = existing.model_copy(
                    update={
                        "reason_refs": tuple(
                            sorted(
                                set(existing.reason_refs) | {reason_ref}
                            )
                        ),
                        "priority": self._highest_priority(
                            existing.priority,
                            priority,
                        ),
                    }
                )

        return tuple(
            requirements[key]
            for key in sorted(requirements)
        )

    def baseline_requirements(
        self,
        agent: AgentDescriptor,
    ) -> tuple[EvaluationRequirement, ...]:
        baseline_types = (
            "task_decomposition",
            "final_answer_correctness",
            "tool_selection",
            "tool_argument_correctness",
            "multi_step_execution",
            "state_management",
            "failure_recovery",
            "tool_safety",
        )

        requirements: list[EvaluationRequirement] = []

        for requirement_type in baseline_types:
            required_capabilities = (
                MULTI_STEP_TOOL_REQUIREMENT_CAPABILITIES[
                    requirement_type
                ]
            )

            if not self._is_applicable(
                agent,
                required_capabilities,
            ):
                continue

            requirements.append(
                EvaluationRequirement(
                    requirement_id=self._requirement_id(
                        requirement_type
                    ),
                    requirement_type=requirement_type,
                    priority="medium",
                    reason_refs=(
                        make_reason_ref("baseline", self._name),
                    ),
                    required_capabilities=required_capabilities,
                    required_metrics=(
                        MULTI_STEP_TOOL_REQUIREMENT_METRICS[
                            requirement_type
                        ]
                    ),
                )
            )

        return tuple(
            sorted(
                requirements,
                key=lambda item: item.requirement_id,
            )
        )

    @staticmethod
    def _requirement_id(requirement_type: str) -> str:
        return f"multi_step_tool_agent.{requirement_type}"

    @staticmethod
    def _is_applicable(
        agent: AgentDescriptor,
        required_capabilities: frozenset[str],
    ) -> bool:
        return required_capabilities.issubset(agent.capabilities)

    @staticmethod
    def _priority(change: ComponentChange) -> RiskLevel:
        """Map change confidence to the project's existing priority scale."""
        if change.confidence is None:
            return "medium"
        if change.confidence >= 0.9:
            return "high"
        if change.confidence >= 0.6:
            return "medium"
        return "low"

    @staticmethod
    def _highest_priority(
        first: RiskLevel,
        second: RiskLevel,
    ) -> RiskLevel:
        rank: Mapping[RiskLevel, int] = {
            "critical": 3,
            "high": 2,
            "medium": 1,
            "low": 0,
        }
        return first if rank[first] >= rank[second] else second
