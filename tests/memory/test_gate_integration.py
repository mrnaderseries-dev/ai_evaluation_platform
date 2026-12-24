"""Integration contracts for the Memory Gate.

These tests exist because the shipped ``ai_eval_platform.memory.gate`` module
was, before Phase 0:

* unimportable when imported before ``ai_eval_platform.planning`` (circular
  import), and
* unable to return a decision at all, because it called three methods that were
  never written (``_parse_llm_output``, ``_validate_candidates``,
  ``_build_rationale``).

``tests/memory/test_gate.py`` covers the pure contract in process. This module
covers the two things that file structurally cannot: the import order in a
*fresh* interpreter, and the safety property that a Memory Gate can never add
requirements to a plan.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ai_eval_platform.memory.gate import MemoryGate
from ai_eval_platform.memory.models import MemoryEvidenceRecord
from ai_eval_platform.planning import (
    AgentDescriptor as PlanningAgentDescriptor,
    ChangeDescription,
    ComponentChange,
    DatasetDescriptor,
    EvaluationPlan,
    EvaluationPlanner,
)
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import AgenticRAGStrategy, StrategyRegistry
from ai_eval_platform.routing import (
    AgentDescriptor as RoutingAgentDescriptor,
    AgentRoutingRegistry,
)
from ai_eval_platform.routing.models import DatasetSelection

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeStore:
    def __init__(self, records=()):
        self.records = tuple(records)

    def fetch_for_agent(self, agent_id: str):
        return self.records


class ProposingLLM:
    """A deliberately simple, honest stand-in for a provider adapter.

    It is injected explicitly; nothing in production code defaults to it.
    """

    def __init__(self, payload):
        self.payload = payload
        self.prompts: list[str] = []

    def generate(self, prompt: str, *, temperature: float = 0.0) -> str:
        self.prompts.append(prompt)
        return json.dumps(self.payload)


class RoutingStub:
    """Minimal routing strategy: echoes the descriptor, pins one dataset."""

    def __init__(self) -> None:
        self._agent_types = frozenset({"agentic_rag"})

    @property
    def supported_agent_types(self) -> frozenset[str]:
        return self._agent_types

    def identify_agent(self, agent):
        from ai_eval_platform.routing.models import AgentProfile

        return AgentProfile(
            agent_id=agent.agent_id,
            agent_type=agent.agent_type,
            protocol=agent.protocol,
            capabilities=agent.capabilities,
            agent_version=agent.agent_version,
        )

    def select_dataset(self, profile):
        return DatasetSelection(
            dataset_ids=("ds-1",),
            dataset_version_id="ds-1-v1",
            strategy_name="routing-stub",
            rationale=("Pinned dataset for the memory-gate integration test.",),
        )


def _evidence(evidence_id: str = "ev-001", capability: str = "retrieval"):
    return MemoryEvidenceRecord(
        evidence_id=evidence_id,
        kind="signal",
        agent_id="agent-1",
        capability=capability,
        priority="high",
        rationale="Repeated retrieval regressions on this component.",
        recurrence_count=3,
    )


def _candidate(**overrides):
    candidate = {
        "test_name": "retrieval-regression-check",
        "capability": "retrieval",
        "rationale": "Historical retrieval regressions justify a targeted check.",
        "evidence_ids": ["ev-001"],
        "dataset_ids": ["ds-1"],
        "dataset_version_id": "ds-1-v1",
    }
    candidate.update(overrides)
    return candidate


def _context():
    return {
        "kind": "retriever",
        "description": "Swap the retrieval backend.",
        "capabilities": ["retrieval"],
        "registered_capabilities": ["retrieval"],
        "affected_components": ["retriever"],
    }


def _selection(dataset_ids=("ds-1",), dataset_version_id="ds-1-v1"):
    return DatasetSelection(
        dataset_ids=tuple(dataset_ids),
        dataset_version_id=dataset_version_id,
        strategy_name="routing-stub",
    )


# ---------------------------------------------------------------------------
# 1. Import order in a fresh interpreter (the original P0 failure)
# ---------------------------------------------------------------------------


def test_gate_imports_before_planning_in_a_fresh_interpreter():
    """The original failure: importing the gate first raised ImportError."""
    script = (
        "import ai_eval_platform.memory.gate as g;"
        "assert hasattr(g, 'MemoryGate');"
        "assert hasattr(g.MemoryGate, '_parse_llm_output');"
        "assert hasattr(g.MemoryGate, '_validate_candidates');"
        "print('ok')"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT / "src"), str(REPO_ROOT), env.get("PYTHONPATH", "")]
    )

    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=120,
    )

    assert completed.returncode == 0, (
        "importing the Memory Gate before planning must not raise:\n"
        f"stdout={completed.stdout}\nstderr={completed.stderr}"
    )
    assert "ok" in completed.stdout


def test_gate_does_not_import_the_planning_package():
    """Guards the dependency direction: planning -> memory, never the reverse."""
    import ast

    import ai_eval_platform.memory.gate as gate_module

    tree = ast.parse(Path(gate_module.__file__).read_text(encoding="utf-8"))

    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)

    assert not [name for name in imported if name.startswith("ai_eval_platform.planning")], (
        f"the Memory Gate must not import planning; found {imported}"
    )


# ---------------------------------------------------------------------------
# 2. The gate can actually produce a decision (the original AttributeError)
# ---------------------------------------------------------------------------


def test_gate_returns_a_validated_candidate_when_an_adapter_is_injected():
    llm = ProposingLLM(
        {"candidates": [_candidate()], "rationale": "Retrieval regressed twice."}
    )
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([_evidence()]))

    decision = gate.evaluate(
        agent_id="agent-1",
        agent_type="agentic_rag",
        change_context=_context(),
        routing_selection=_selection(),
    )

    assert len(decision.candidates) == 1
    assert decision.candidates[0].test_name == "retrieval-regression-check"
    assert decision.candidates[0].dataset_version_id == "ds-1-v1"
    assert decision.evidence_ids == ("ev-001",)
    assert "accepted 1" in decision.rationale.lower()
    assert llm.prompts, "the injected adapter must actually be consulted"


def test_candidate_with_an_unrouted_dataset_version_is_rejected():
    """Routing pinned ds-1-v1; a candidate may not substitute another version."""
    llm = ProposingLLM(
        {
            "candidates": [_candidate(dataset_version_id="ds-1-v2")],
            "rationale": "proposal",
        }
    )
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([_evidence()]))

    decision = gate.evaluate(
        agent_id="agent-1",
        agent_type="agentic_rag",
        change_context=_context(),
        routing_selection=_selection(),
    )

    assert decision.candidates == ()
    assert "rejected 1" in decision.rationale.lower()


def test_unconfigured_gate_is_distinguishable_from_no_evidence():
    """No adapter must not be reported as 'no evidence found'."""
    unconfigured = MemoryGate(evidence_store=FakeStore([_evidence()]))
    decision = unconfigured.evaluate(
        agent_id="agent-1",
        agent_type="agentic_rag",
        change_context=_context(),
        routing_selection=_selection(),
    )

    assert decision.candidates == ()
    assert "no llm adapter configured" in decision.rationale.lower()
    assert "no historical evidence" not in decision.rationale.lower()
    assert decision.evidence_ids == ("ev-001",)


# ---------------------------------------------------------------------------
# 3. Safety property: the gate can never add plan requirements
# ---------------------------------------------------------------------------


def _changes() -> ChangeDescription:
    return ChangeDescription(
        change_id="change-1",
        agent_id="agent-1",
        from_agent_version_id="v1",
        to_agent_version_id="v2",
        changes=(
            ComponentChange(
                component="retriever",
                change_type="retriever",
                operation="modified",
                source="version_diff",
                before_fingerprint="fp-before",
                after_fingerprint="fp-after",
            ),
        ),
        completeness="complete",
    )


def _datasets():
    return [
        DatasetDescriptor(
            dataset_version_id="ds-1",
            dataset_id="ds-1",
            capabilities_covered=frozenset({"retrieval", "grounding"}),
            requirement_types_covered=frozenset(
                {
                    "answer_correctness",
                    "groundedness",
                    "ranking_quality",
                    "retrieval_latency",
                    "retrieval_recall",
                }
            ),
            quality_status="validated",
            validation_evidence_refs=("ev-001",),
            is_active=True,
        )
    ]


def _plan(with_gate: bool) -> EvaluationPlan:
    from ai_eval_platform.planning import EvaluationPlanningOrchestrator

    gate = None
    if with_gate:
        gate = MemoryGate(
            llm=ProposingLLM(
                {
                    "candidates": [_candidate()],
                    "rationale": "Historical retrieval regressions recur.",
                }
            ),
            evidence_store=FakeStore([_evidence()]),
        )

    orchestrator = EvaluationPlanningOrchestrator(
        registry=AgentRoutingRegistry([RoutingStub()]),
        planner=EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()])),
        memory_gate=gate,
    )

    return orchestrator.plan(
        routing_descriptor=RoutingAgentDescriptor(
            agent_id="agent-1",
            agent_type="agentic_rag",
            protocol="http",
            capabilities=frozenset({"retrieval", "grounding"}),
            agent_version="2.0.0",
        ),
        changes=_changes(),
        datasets=_datasets(),
    )


def test_memory_gate_suggestions_cannot_create_or_modify_requirements():
    """The gate proposes; the planner decides. Requirements must be identical."""
    without_gate = _plan(with_gate=False)
    with_gate = _plan(with_gate=True)

    assert with_gate.requirements == without_gate.requirements
    assert with_gate.plan_id == without_gate.plan_id
    assert with_gate.dataset_matches == without_gate.dataset_matches
    assert with_gate.status == without_gate.status


def test_memory_gate_candidate_is_recorded_as_advisory_only():
    """The suggestion must be visible for audit, but never become a requirement."""
    plan = _plan(with_gate=True)

    advisory = [line for line in plan.limitations if "Advisory suggestion recorded" in line]

    assert advisory, "an accepted candidate must remain visible in the plan record"
    assert "retrieval-regression-check" in advisory[0]
    assert '"status": "advisory_only"' in advisory[0]


def test_baseline_requirements_are_present_with_and_without_the_gate():
    """Mandatory baseline tests must never be removable by the gate."""
    without_gate = _plan(with_gate=False)
    with_gate = _plan(with_gate=True)

    baseline_reqs = {
        req.requirement_type
        for req in without_gate.requirements
        if any(ref.startswith("baseline:") for ref in req.reason_refs)
    }

    assert baseline_reqs, "the strategy must declare baseline requirements"
    assert baseline_reqs <= {req.requirement_type for req in with_gate.requirements}


@pytest.mark.parametrize(
    "payload",
    [
        {"candidates": "not-a-list", "rationale": "x"},
        {"candidates": [], "rationale": "   "},
        {"rationale": "missing candidates key"},
    ],
)
def test_malformed_adapter_output_never_reaches_the_plan(payload):
    gate = MemoryGate(
        llm=ProposingLLM(payload), evidence_store=FakeStore([_evidence()])
    )

    decision = gate.evaluate(
        agent_id="agent-1",
        agent_type="agentic_rag",
        change_context=_context(),
        routing_selection=_selection(),
    )

    assert decision.candidates == ()
    assert "malformed" in decision.rationale.lower()
