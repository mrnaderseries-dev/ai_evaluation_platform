from __future__ import annotations

import json

import pytest

from ai_eval_platform.memory.gate import MemoryGate, _LLMWrapper
from ai_eval_platform.memory.models import GateDecision, MemoryEvidenceRecord, MemoryTestCandidate
from ai_eval_platform.routing.models import DatasetSelection


def make_evidence(
    evidence_id: str = "ev-001",
    kind: str = "signal",
    agent_id: str = "agent-1",
    capability: str | None = "auth",
    priority: str = "high",
    rationale: str = "Repeated authentication regression",
    recurrence_count: int = 2,
) -> MemoryEvidenceRecord:
    return MemoryEvidenceRecord(
        evidence_id=evidence_id,
        kind=kind,
        agent_id=agent_id,
        capability=capability,
        priority=priority,
        rationale=rationale,
        recurrence_count=recurrence_count,
    )


class FakeStore:
    def __init__(self, records=(), error: Exception | None = None):
        self.records = tuple(records)
        self.error = error
        self.requested_agent_id = None

    def fetch_for_agent(self, agent_id: str):
        self.requested_agent_id = agent_id
        if self.error:
            raise self.error
        return self.records


class FakeLLM:
    def __init__(self, payload=None, error: Exception | None = None, raw: str | None = None):
        self.payload = payload if payload is not None else {
            "candidates": [],
            "rationale": "No additional tests were justified.",
        }
        self.error = error
        self.raw = raw
        self.prompt = None

    def generate(self, prompt: str, *, temperature: float = 0.0) -> str:
        self.prompt = prompt
        if self.error:
            raise self.error
        if self.raw is not None:
            return self.raw
        return json.dumps(self.payload)


def selection(dataset_ids=("ds1",), dataset_version_id=None):
    return DatasetSelection(
        dataset_ids=tuple(dataset_ids),
        dataset_version_id=dataset_version_id,
        strategy_name="test-strategy",
    )


def valid_candidate(**overrides):
    candidate = {
        "test_name": "authentication-regression-check",
        "capability": "auth",
        "rationale": "Historical authentication regressions justify a targeted check.",
        "evidence_ids": ["ev-001"],
        "dataset_ids": ["ds1"],
        "dataset_version_id": None,
    }
    candidate.update(overrides)
    return candidate


def context():
    return {
        "kind": "code",
        "description": "Modify authentication service",
        "capabilities": ["auth"],
        "registered_capabilities": ["auth"],
        "affected_components": ["authentication-service"],
    }


def test_fake_wrapper_returns_valid_json_but_is_not_a_real_provider():
    wrapper = _LLMWrapper(available=True)
    result = json.loads(wrapper.generate("test prompt"))
    assert result["candidates"] == []
    assert "rationale" in result
    assert wrapper.model == "deterministic-fake"


def test_fake_wrapper_unavailable_raises():
    with pytest.raises(RuntimeError, match="unavailable"):
        _LLMWrapper(available=False).generate("test prompt")


def test_no_evidence_preserves_baseline_without_calling_llm():
    llm = FakeLLM()
    gate = MemoryGate(llm=llm, evidence_store=FakeStore())
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "baseline" in decision.rationale.lower()
    assert llm.prompt is None


def test_evidence_retrieval_failure_is_distinguished_from_no_evidence():
    gate = MemoryGate(evidence_store=FakeStore(error=RuntimeError("db down")))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "retrieval failed" in decision.rationale.lower()


def test_valid_candidate_is_parsed_and_keeps_provenance():
    llm = FakeLLM({"candidates": [valid_candidate()], "rationale": "Prior auth regressions recur."})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert len(decision.candidates) == 1
    candidate = decision.candidates[0]
    assert isinstance(candidate, MemoryTestCandidate)
    assert candidate.evidence_ids == ("ev-001",)
    assert candidate.dataset_ids == ("ds1",)
    assert decision.evidence_ids == ("ev-001",)
    assert "accepted 1" in decision.rationale.lower()


def test_unknown_evidence_reference_is_rejected():
    llm = FakeLLM({"candidates": [valid_candidate(evidence_ids=["not-retrieved"])], "rationale": "proposal"})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "rejected 1" in decision.rationale.lower()


def test_unknown_capability_is_rejected_when_registry_is_explicit():
    llm = FakeLLM({"candidates": [valid_candidate(capability="made-up")], "rationale": "proposal"})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()


def test_dataset_identity_must_respect_routing_selection():
    llm = FakeLLM({"candidates": [valid_candidate(dataset_ids=["other-dataset"])], "rationale": "proposal"})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(("ds1",)),
    )
    assert decision.candidates == ()


def test_explicit_dataset_version_must_match_routing():
    llm = FakeLLM({"candidates": [valid_candidate(dataset_version_id="version-2")], "rationale": "proposal"})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(("ds1",), dataset_version_id="version-1"),
    )
    assert decision.candidates == ()


def test_duplicate_candidates_are_removed_deterministically():
    item = valid_candidate()
    llm = FakeLLM({"candidates": [item, dict(item)], "rationale": "duplicate proposal"})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert len(decision.candidates) == 1


def test_malformed_llm_json_falls_back_to_baseline():
    gate = MemoryGate(
        llm=FakeLLM(raw="not json"), evidence_store=FakeStore([make_evidence()])
    )
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "malformed" in decision.rationale.lower()


def test_llm_failure_falls_back_to_baseline():
    gate = MemoryGate(
        llm=FakeLLM(error=RuntimeError("provider down")),
        evidence_store=FakeStore([make_evidence()]),
    )
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "baseline" in decision.rationale.lower()


def test_evidence_for_another_agent_is_ignored():
    gate = MemoryGate(
        llm=FakeLLM({"candidates": [valid_candidate()], "rationale": "proposal"}),
        evidence_store=FakeStore([make_evidence(agent_id="agent-2")]),
    )
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "no historical evidence" in decision.rationale.lower()


def test_missing_candidate_fields_are_rejected():
    llm = FakeLLM({"candidates": [{"test_name": "missing-fields"}], "rationale": "proposal"})
    gate = MemoryGate(llm=llm, evidence_store=FakeStore([make_evidence()]))
    decision = gate.evaluate(
        agent_id="agent-1", agent_type="code", change_context=context(),
        routing_selection=selection(),
    )
    assert decision.candidates == ()
    assert "rejected 1" in decision.rationale.lower()


def test_llm_output_requires_rationale_and_candidates_array():
    with pytest.raises(ValueError):
        MemoryGate._parse_llm_output('{"candidates": "not-an-array", "rationale": "x"}')
    with pytest.raises(ValueError):
        MemoryGate._parse_llm_output('{"candidates": [], "rationale": " "}')


def test_evidence_model_rejects_invalid_recurrence_count():
    with pytest.raises(ValueError, match="recurrence_count"):
        make_evidence(recurrence_count=0)


def test_gate_decision_rejects_blank_rationale():
    with pytest.raises(ValueError, match="rationale"):
        GateDecision(rationale=" ")
