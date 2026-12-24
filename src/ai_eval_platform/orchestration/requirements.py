"""Expected work for a signal-driven orchestration run.

The Expected Evaluation Matrix itself lives in
:mod:`ai_eval_platform.release.matrix` and is reused unchanged. This module only
answers *which* extra components a plan needs, and why, so the matrix is derived
from the plan's real content instead of a hard-coded universal list.

Derivation rules (each one is recorded as a human-readable reason, so the
matrix can answer "why was this component required?"):

* **Detectors** — exactly the detectors the orchestrator was configured with.
  A detector that is not wired cannot be required; a wired detector is required,
  because its signals are what makes the run signal-driven.
* **Relationship analysis** — required when the plan compares two agent
  versions, i.e. whenever there is a change whose evidence could be related.
* **Statistical analysis** — required when the plan selected at least one
  dataset version, because that is where numeric summaries come from.
* **Memory Gate** — required for every plan with an agent identity: it always
  produces a decision (possibly "no relevant history"), and that decision is
  evidence rather than a release verdict.
* **CI evaluation** — declared only when a CI result producer is wired. It is
  required only when the caller says CI gates this change.
* **RCA** — required when the plan's change is risk-bearing
  (``plan.metadata['change_kind']`` in :data:`RISK_BEARING_CHANGE_KINDS`) or the
  caller explicitly requires it. It depends on every upstream evidence producer.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Callable

from ai_eval_platform.planning.domain import EvaluationPlan
from ai_eval_platform.release.matrix import (
    ComponentKind,
    ExpectedComponent,
)

#: Change kinds for which an RCA report is a required part of the evidence set.
RISK_BEARING_CHANGE_KINDS: frozenset[str] = frozenset(
    {"regression", "anomaly", "drift", "incident"}
)

RELATIONSHIP_COMPONENT_ID = "analysis:relationship"
STATISTICAL_COMPONENT_ID = "analysis:statistical"
MEMORY_GATE_COMPONENT_ID = "memory_gate"
CI_COMPONENT_ID = "ci"
RCA_COMPONENT_ID = "rca"


def detector_component_id(name: str) -> str:
    return f"detector:{name}"


def _fingerprint(plan: EvaluationPlan, component_id: str) -> str:
    """Deterministic digest of the inputs a component is expected to consume."""
    payload = {
        "component": component_id,
        "plan_id": plan.plan_id,
        "agent_id": plan.agent_id,
        "agent_type": plan.agent_type,
        "from_agent_version_id": plan.from_agent_version_id,
        "to_agent_version_id": plan.to_agent_version_id,
        "selected_dataset_version_ids": sorted(plan.selected_dataset_version_ids),
        "strategy_name": plan.strategy_name,
        "strategy_version": plan.strategy_version,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class OrchestrationRequirements:
    """Which orchestration components a run expects, and why."""

    detector_names: tuple[str, ...] = ()
    require_relationship_analysis: bool = True
    require_statistical_analysis: bool = True
    require_memory_gate: bool = True
    require_rca: bool = False
    declare_ci: bool = False
    require_ci: bool = False
    #: component_id -> why it is (or is not) required.
    reasons: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.require_ci and not self.declare_ci:
            raise ValueError(
                "require_ci=True needs declare_ci=True: a CI component that is "
                "never declared cannot be required."
            )
        if len(set(self.detector_names)) != len(self.detector_names):
            raise ValueError("detector_names must be unique.")

    @classmethod
    def for_plan(
        cls,
        plan: EvaluationPlan,
        *,
        detector_names: tuple[str, ...] = (),
        require_rca: bool | None = None,
        declare_ci: bool = False,
        require_ci: bool = False,
    ) -> "OrchestrationRequirements":
        """Derive requirements from a plan and the wired components."""
        change_kind = str(plan.metadata.get("change_kind", "")).lower()
        rca_required = (
            change_kind in RISK_BEARING_CHANGE_KINDS
            if require_rca is None
            else require_rca
        )

        reasons: dict[str, str] = {}

        for name in detector_names:
            reasons[detector_component_id(name)] = (
                f"Detector '{name}' is configured for this orchestration."
            )

        reasons[RELATIONSHIP_COMPONENT_ID] = (
            "The plan compares two agent versions; relationship evidence is "
            "expected."
        )
        reasons[STATISTICAL_COMPONENT_ID] = (
            "The plan selected dataset version(s) "
            f"{sorted(plan.selected_dataset_version_ids)!r}; numeric summaries "
            "are expected."
        )
        reasons[MEMORY_GATE_COMPONENT_ID] = (
            f"Memory Gate is evaluated against history for agent "
            f"'{plan.agent_id}'."
        )

        if declare_ci:
            reasons[CI_COMPONENT_ID] = (
                "A CI result producer is wired; the result is required."
                if require_ci
                else "A CI result producer is wired; the result is optional."
            )
        else:
            reasons[CI_COMPONENT_ID] = (
                "No CI result producer is wired, so CI is not expected for "
                "this run."
            )

        reasons[RCA_COMPONENT_ID] = (
            f"Change kind '{change_kind}' is risk-bearing; RCA is required."
            if rca_required and change_kind
            else (
                "RCA was requested explicitly."
                if rca_required
                else "The change is not risk-bearing; RCA is not required."
            )
        )

        return cls(
            detector_names=tuple(detector_names),
            require_relationship_analysis=True,
            require_statistical_analysis=bool(
                plan.selected_dataset_version_ids
            ),
            require_memory_gate=True,
            require_rca=rca_required,
            declare_ci=declare_ci,
            require_ci=require_ci,
            reasons=reasons,
        )

    def components(self, plan: EvaluationPlan) -> tuple[ExpectedComponent, ...]:
        """The extra matrix components implied by these requirements."""
        evaluation_ids = tuple(
            sorted(
                {
                    f"evaluation:{version_id}:{dataset_version_id}"
                    for version_id in (
                        plan.from_agent_version_id,
                        plan.to_agent_version_id,
                    )
                    for dataset_version_id in plan.selected_dataset_version_ids
                }
            )
        )

        components: list[ExpectedComponent] = []

        for name in self.detector_names:
            component_id = detector_component_id(name)
            components.append(
                ExpectedComponent(
                    component_id=component_id,
                    kind=ComponentKind.DETECTOR,
                    required=True,
                    component_instance_key=name,
                    input_fingerprint=_fingerprint(plan, component_id),
                    description=(
                        f"Detector '{name}' executed for this run and its "
                        "signals were persisted before dependent analysis."
                    ),
                )
            )

        detector_ids = tuple(
            detector_component_id(name) for name in self.detector_names
        )

        if self.require_relationship_analysis:
            components.append(
                ExpectedComponent(
                    component_id=RELATIONSHIP_COMPONENT_ID,
                    kind=ComponentKind.RELATIONSHIP_ANALYSIS,
                    required=True,
                    component_instance_key="relationship_analysis",
                    dependency_keys=detector_ids,
                    input_fingerprint=_fingerprint(
                        plan, RELATIONSHIP_COMPONENT_ID
                    ),
                    description=(
                        "Relationship analysis produced a persisted analysis "
                        "over this agent's evidence."
                    ),
                )
            )

        if self.require_statistical_analysis:
            components.append(
                ExpectedComponent(
                    component_id=STATISTICAL_COMPONENT_ID,
                    kind=ComponentKind.STATISTICAL_ANALYSIS,
                    required=True,
                    component_instance_key="evaluation_statistics",
                    dependency_keys=tuple(
                        sorted((*detector_ids, *evaluation_ids))
                    ),
                    input_fingerprint=_fingerprint(
                        plan, STATISTICAL_COMPONENT_ID
                    ),
                    description=(
                        "Statistical summaries were computed for every "
                        "evaluation run in this execution."
                    ),
                )
            )

        if self.require_memory_gate:
            components.append(
                ExpectedComponent(
                    component_id=MEMORY_GATE_COMPONENT_ID,
                    kind=ComponentKind.MEMORY_GATE,
                    required=True,
                    component_instance_key="memory_gate",
                    dependency_keys=tuple(
                        sorted((*detector_ids, *evaluation_ids))
                    ),
                    input_fingerprint=_fingerprint(
                        plan, MEMORY_GATE_COMPONENT_ID
                    ),
                    description=(
                        "Memory Gate produced an advisory decision from "
                        "history belonging to this agent only."
                    ),
                )
            )

        if self.declare_ci:
            components.append(
                ExpectedComponent(
                    component_id=CI_COMPONENT_ID,
                    kind=ComponentKind.CI_CD,
                    required=self.require_ci,
                    component_instance_key="ci",
                    input_fingerprint=_fingerprint(plan, CI_COMPONENT_ID),
                    description=(
                        "The CI check result for this change was collected as "
                        "evidence."
                    ),
                )
            )

        if self.require_rca:
            upstream = list(detector_ids)
            if self.require_relationship_analysis:
                upstream.append(RELATIONSHIP_COMPONENT_ID)
            if self.require_statistical_analysis:
                upstream.append(STATISTICAL_COMPONENT_ID)
            if self.require_memory_gate:
                upstream.append(MEMORY_GATE_COMPONENT_ID)
            if self.declare_ci:
                upstream.append(CI_COMPONENT_ID)

            components.append(
                ExpectedComponent(
                    component_id=RCA_COMPONENT_ID,
                    kind=ComponentKind.RCA,
                    required=True,
                    component_instance_key="hybrid_rca",
                    dependency_keys=tuple(sorted(upstream)),
                    input_fingerprint=_fingerprint(plan, RCA_COMPONENT_ID),
                    description=(
                        "RCA correlated the detector, analysis, CI and Memory "
                        "Gate evidence into a persisted report."
                    ),
                )
            )

        return tuple(components)

    def as_callable(self) -> Callable[[EvaluationPlan], tuple[ExpectedComponent, ...]]:
        """Adapter for ``ReleaseEvaluationService(extra_required_components=...)``."""

        def resolve(plan: EvaluationPlan) -> tuple[ExpectedComponent, ...]:
            return self.components(plan)

        return resolve


__all__ = [
    "CI_COMPONENT_ID",
    "MEMORY_GATE_COMPONENT_ID",
    "OrchestrationRequirements",
    "RCA_COMPONENT_ID",
    "RELATIONSHIP_COMPONENT_ID",
    "RISK_BEARING_CHANGE_KINDS",
    "STATISTICAL_COMPONENT_ID",
    "detector_component_id",
]
