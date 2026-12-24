"""Phase 8 — detectors run first and downstream stages consume persisted signals."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ai_eval_platform.orchestration import detector_component_id
from ai_eval_platform.orchestration.stages import DetectorStage, StatisticalStage
from ai_eval_platform.release import CompletionBarrierError
from ai_eval_platform.root_cause.domain import RCAReport
from ai_eval_platform.storage.models import (
    PolicyDecision,
    RootCauseAnalysis,
)
from ai_eval_platform.storage.repositories import PersistedSignalRepository

from tests.orchestration.conftest import binding, make_orchestrator
from tests.release.conftest import BASELINE_VERSION


class LoggingDetectorStage(DetectorStage):
    """Records when the detector stage starts and finishes."""

    def __init__(self, binding, session_factory, events):
        super().__init__(binding, session_factory)
        self._events = events

    def run(self, context, outcomes):
        self._events.append(("stage:start", self.component_id))
        outcome = super().run(context, outcomes)
        self._events.append(("stage:end", f"{self.component_id}:{outcome.status.value}"))
        return outcome


class ProbeStatisticalStage(StatisticalStage):
    """Records how many signals the database already holds for this run."""

    def __init__(self, session_factory, events):
        super().__init__(session_factory)
        self._events = events

    def run(self, context, outcomes):
        with self._session_factory() as session:
            persisted = PersistedSignalRepository(
                session
            ).list_for_evaluation_run(context.evaluation_run_ids[0])
        self._events.append(("statistical:signals", len(persisted)))
        return super().run(context, outcomes)


def _stages(session_factory, events, *, detector_binding):
    from ai_eval_platform.orchestration.stages import (
        MemoryGateStage,
        RelationshipStage,
    )

    # Deliberately registered *after* the statistical stage: execution order
    # must come from the matrix's dependency graph, not from this list.
    return (
        ProbeStatisticalStage(session_factory, events),
        LoggingDetectorStage(detector_binding, session_factory, events),
        RelationshipStage(session_factory),
        MemoryGateStage(session_factory),
    )


def test_detector_signals_are_persisted_before_dependent_analysis(
    session_factory, seeded, plan
):
    events: list[tuple[str, object]] = []
    detector_binding = binding("drift", findings=2)
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(detector_binding,),
        stages=_stages(session_factory, events, detector_binding=detector_binding),
    )

    orchestrator.run(plan, idempotency_key="order-1")

    names = [name for name, _value in events]

    assert names.index("stage:end") < names.index("statistical:signals")

    signal_count = dict(events)["statistical:signals"]
    assert signal_count == 2

    assert ("stage:end", "detector:drift:succeeded") in events


def test_statistical_analysis_is_recorded_and_feeds_the_barrier(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory, plan, detectors=(binding("drift"),)
    )

    result = orchestrator.run(plan, idempotency_key="order-2")
    states = orchestrator.component_states(result.execution_id)

    assert states["analysis:statistical"] == "succeeded"
    assert states["analysis:relationship"] == "succeeded_no_findings"
    assert states["memory_gate"] == "succeeded_no_findings"
    assert result.release.outcome == "allowed"


def test_detector_failure_blocks_dependents_and_the_policy_engine(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(binding("drift", fail=True),),
        require_rca=True,
    )

    with pytest.raises(CompletionBarrierError) as excinfo:
        orchestrator.run(plan, idempotency_key="order-3")

    unmet = excinfo.value.unmet_requirements

    assert f"{detector_component_id('drift')}.succeeded" in unmet
    assert "analysis:statistical.succeeded" in unmet
    assert "rca.succeeded" in unmet

    with session_factory() as session:
        assert session.scalar(select(PolicyDecision)) is None


def test_rca_correlates_the_upstream_evidence(session_factory, seeded, plan):
    orchestrator = make_orchestrator(
        session_factory,
        plan,
        detectors=(binding("drift"),),
        require_rca=True,
    )

    result = orchestrator.run(plan, idempotency_key="order-4")

    assert orchestrator.component_states(result.execution_id)["rca"] == (
        "succeeded"
    )

    with session_factory() as session:
        row = session.scalar(
            select(RootCauseAnalysis).where(
                RootCauseAnalysis.investigation_id
                == f"rca:{result.execution_id}"
            )
        )

    assert row is not None
    report = RCAReport.model_validate(dict(row.report))

    artifact_ids = {
        reference.evidence_id
        for hypothesis in report.hypotheses
        for reference in hypothesis.evidence
    }

    assert any(item.startswith("signal:") for item in artifact_ids)
    assert any(item.startswith("statistical_analysis:") for item in artifact_ids)


def test_optional_component_failure_does_not_block_the_run(
    session_factory, seeded, plan
):
    """A failed optional component is recorded and preserved, not fatal."""
    from ai_eval_platform.orchestration import ComponentOutcome
    from ai_eval_platform.orchestration.stages import (
        MemoryGateStage,
        RelationshipStage,
        StatisticalStage,
    )
    from ai_eval_platform.release import ComponentKind, ComponentStatus

    class FailingOptionalCiStage:
        component_id = "ci"
        kind = ComponentKind.CI_CD

        def run(self, context, outcomes):
            return ComponentOutcome(
                component_id="ci",
                status=ComponentStatus.FAILED,
                error_category="CiFailed",
                summary="The CI check failed, but it is optional for this run.",
            )

    stages = (
        RelationshipStage(session_factory),
        StatisticalStage(session_factory),
        MemoryGateStage(session_factory),
        FailingOptionalCiStage(),
    )

    orchestrator = make_orchestrator(
        session_factory,
        plan,
        stages=stages,
        declare_ci=True,
        require_ci=False,
    )

    result = orchestrator.run(plan, idempotency_key="order-5")
    states = orchestrator.component_states(result.execution_id)

    assert states["ci"] == "failed"
    assert result.release.outcome == "allowed"
