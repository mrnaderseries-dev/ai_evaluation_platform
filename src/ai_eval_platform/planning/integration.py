
from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from ..memory.gate import MemoryGate
from ..routing import (
    AgentDescriptor as RoutingAgentDescriptor,
    AgentRoutingDispatcher,
    AgentRoutingRegistry,
)
from ..storage.repositories import EvidenceRepository
from .domain import (
    AgentDescriptor as PlanningAgentDescriptor,
    ChangeDescription,
    DatasetDescriptor,
    EvaluationPlan,
    RiskEvidence,
)
from .planner import DEFAULT_POLICY_VERSION, EvaluationPlanner, PlanRequest


_OBSERVED_RISK_SOURCES: frozenset[str] = frozenset({"signal", "rca_finding"})


class RoutingToPlanningAdapter:
    def __init__(self, dispatcher: AgentRoutingDispatcher) -> None:
        self._dispatcher = dispatcher

    def adapt(self, routing_descriptor: RoutingAgentDescriptor) -> PlanningAgentDescriptor:
        return PlanningAgentDescriptor(
            agent_id=routing_descriptor.agent_id,
            agent_type=routing_descriptor.agent_type,
            capabilities=routing_descriptor.capabilities,
            agent_version=routing_descriptor.agent_version,
            metadata=dict(routing_descriptor.metadata),
        )


class PriorEvidenceProvider:
    def __init__(self, session: Session) -> None:
        self._repository = EvidenceRepository(session)

    def fetch_for_agent(
        self,
        agent_id: str,
        *,
        domain: str = "evaluation",
        limit: int = 100,
    ) -> tuple[RiskEvidence, ...]:
        records = self._repository.list_for_subject(
            subject_type="agent", subject_id=agent_id, domain=domain, limit=limit
        )
        evidence: list[RiskEvidence] = []
        for record in records:
            if record.source not in _OBSERVED_RISK_SOURCES:
                continue
            if record.agent_id is not None and record.agent_id != agent_id:
                continue
            try:
                evidence.append(
                    RiskEvidence(
                        evidence_id=record.evidence_id,
                        kind=record.source,  # type: ignore[arg-type]
                        requirement_type=record.evidence_kind,
                        agent_id=record.agent_id,
                        capability=record.attributes.get("capability"),
                        priority=record.attributes.get("priority", "medium"),
                        rationale=record.attributes.get("rationale", ""),
                        recurrence_count=record.attributes.get("recurrence_count", 1),
                    )
                )
            except (ValueError, TypeError):
                # Invalid legacy evidence is skipped; the planner remains deterministic.
                continue
        return tuple(sorted(evidence, key=lambda item: item.evidence_id))


class EvaluationPlanningOrchestrator:
   

    def __init__(
        self,
        registry: AgentRoutingRegistry,
        planner: EvaluationPlanner,
        evidence_provider: PriorEvidenceProvider | None = None,
        memory_gate: MemoryGate | None = None,
    ) -> None:
        self._dispatcher = AgentRoutingDispatcher(registry)
        self._adapter = RoutingToPlanningAdapter(self._dispatcher)
        self._planner = planner
        self._evidence_provider = evidence_provider
        self._memory_gate = memory_gate

    def plan(
        self,
        routing_descriptor: RoutingAgentDescriptor,
        changes: ChangeDescription,
        *,
        datasets: Sequence[Any] = (),
        evidence_limit: int = 100,
        policy_version: str | None = None,
    ) -> EvaluationPlan:
        routing_result = self._dispatcher.dispatch(routing_descriptor)
        planning_agent = self._adapter.adapt(routing_descriptor)
        dataset_items = tuple(datasets)

        evidence: tuple[RiskEvidence, ...] = ()
        if self._evidence_provider is not None:
            evidence = self._evidence_provider.fetch_for_agent(
                routing_descriptor.agent_id, limit=evidence_limit
            )

        selection = routing_result.selection
        routing_limitations: list[str] = list(selection.limitations)
        has_routing_constraint = bool(
            selection.dataset_ids or selection.dataset_version_id is not None
        )
        allowed_version_ids: set[str] = set()

        available_datasets = tuple(
            item for item in dataset_items if isinstance(item, DatasetDescriptor)
        )

        if selection.dataset_version_id is not None:
            # An explicit version is a pin, not an additional candidate. If a
            # dataset identity was also selected, the pinned version must
            # belong to one of those identities.
            pinned = next(
                (
                    item
                    for item in available_datasets
                    if item.dataset_version_id == selection.dataset_version_id
                ),
                None,
            )
            if pinned is None:
                routing_limitations.append(
                    "Routing pinned dataset version was not provided: "
                    f"{selection.dataset_version_id}. No fallback dataset is permitted."
                )
            elif selection.dataset_ids and pinned.dataset_id not in selection.dataset_ids:
                routing_limitations.append(
                    "Routing pinned dataset version does not belong to any selected "
                    "dataset identity; no fallback dataset is permitted."
                )
            else:
                allowed_version_ids.add(pinned.dataset_version_id)

            if selection.dataset_ids:
                unresolved = sorted(
                    dataset_id
                    for dataset_id in selection.dataset_ids
                    if not any(
                        item.dataset_id == dataset_id
                        for item in available_datasets
                    )
                )
                if unresolved:
                    routing_limitations.append(
                        "Routing selected dataset IDs that were not provided: "
                        + ", ".join(unresolved)
                        + ". Those datasets are excluded from planning."
                    )
        elif selection.dataset_ids:
            unresolved = sorted(
                dataset_id
                for dataset_id in selection.dataset_ids
                if not any(
                    item.dataset_id == dataset_id
                    for item in available_datasets
                )
            )
            for dataset in available_datasets:
                if dataset.dataset_id in selection.dataset_ids:
                    allowed_version_ids.add(dataset.dataset_version_id)
            if unresolved:
                routing_limitations.append(
                    "Routing selected dataset IDs that were not provided: "
                    + ", ".join(unresolved)
                    + ". Those datasets are excluded from planning; affected requirements may have coverage gaps."
                )

        advisory_suggestions: list[str] = []
        if self._memory_gate is not None:
            change_context = self._memory_change_context(changes, routing_descriptor)
            try:
                decision = self._memory_gate.evaluate(
                    agent_id=routing_descriptor.agent_id,
                    agent_type=routing_descriptor.agent_type,
                    change_context=change_context,
                    routing_selection=selection,
                )
                for candidate in decision.candidates:
                    advisory_suggestions.append(
                        json.dumps(
                            {
                                "source": "memory_gate",
                                "status": "advisory_only",
                                "test_name": candidate.test_name,
                                "capability": candidate.capability,
                                "rationale": candidate.rationale,
                                "evidence_ids": list(candidate.evidence_ids),
                                "gate_evidence_ids": list(decision.evidence_ids),
                                "dataset_ids": list(candidate.dataset_ids),
                                "dataset_version_id": candidate.dataset_version_id,
                                "gate_rationale": decision.rationale,
                            },
                            sort_keys=True,
                        )
                    )
                if not decision.candidates:
                   
                    routing_limitations.append(
                        "Memory Gate: " + decision.rationale
                    )
            except Exception:
                routing_limitations.append(
                    "Memory Gate failed; baseline evaluation planning was preserved."
                )

        effective_changes = changes
        if routing_limitations:
            effective_changes = changes.model_copy(
                update={
                    "limitations": tuple(
                        dict.fromkeys((*changes.limitations, *routing_limitations))
                    )
                }
            )

        request = PlanRequest(
            agent=planning_agent,
            changes=effective_changes,
            datasets=dataset_items,
            evidence=evidence,
            advisory_suggestions=tuple(advisory_suggestions),
            allowed_dataset_version_ids=(
                tuple(sorted(allowed_version_ids))
                if has_routing_constraint
                else None
            ),
            policy_version=policy_version or DEFAULT_POLICY_VERSION,
        )
        return self._planner.plan(request)

    @staticmethod
    def _memory_change_context(
        changes: ChangeDescription,
        routing_descriptor: RoutingAgentDescriptor,
    ) -> dict[str, Any]:
        details = [item.detail for item in changes.changes if item.detail]
        change_types = sorted({item.change_type for item in changes.changes})
        components = sorted({item.component for item in changes.changes})
        capabilities = sorted(routing_descriptor.capabilities)
        return {
            "change_id": changes.change_id,
            "kind": change_types[0] if len(change_types) == 1 else "mixed" if change_types else "unknown",
            "description": "; ".join(details) or "No textual change description supplied.",
            "affected_components": components,
            "capabilities": capabilities,
            "registered_capabilities": capabilities,
            "changes": [
                {
                    "component": item.component,
                    "change_type": item.change_type,
                    "operation": item.operation,
                    "source": item.source,
                    "detail": item.detail,
                }
                for item in changes.changes
            ],
        }

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}("
            f"evidence_provider={self._evidence_provider is not None}, "
            f"memory_gate={self._memory_gate is not None})"
        )
