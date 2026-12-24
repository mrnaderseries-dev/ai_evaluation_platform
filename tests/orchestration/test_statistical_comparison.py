"""The statistical layer's comparative half runs and persists.

``EvaluationRunComparisonService`` (Mann-Whitney U, bootstrap interval,
rank-biserial effect size, Holm correction) has no other production caller:
before this wiring, a regression it could compute was never persisted and RCA
could never see it. These tests hold the stage to that connection — including
the cases where a comparison must *not* be invented.
"""

from __future__ import annotations

from sqlalchemy import select

from ai_eval_platform.orchestration.stages import StageContext, StatisticalStage
from ai_eval_platform.release.matrix import ComponentStatus
from ai_eval_platform.storage.models import (
    Analysis,
    DifferentialAnalysis,
    EvaluationComponentState,
    EvaluationRun,
)

from tests.orchestration.conftest import make_orchestrator
from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_VERSION_ID,
)


def _evaluation_run(run_id: str, version_id: str, dataset_version_id):
    return EvaluationRun(
        evaluation_run_id=run_id,
        dataset_version_id=dataset_version_id,
        agent_version_id=version_id,
        status="completed",
        total_cases=0,
        passed_cases=0,
        failed_cases=0,
        metrics={},
    )


def test_orchestration_persists_the_baseline_versus_candidate_comparison(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(session_factory, plan)

    result = orchestrator.run(plan, idempotency_key="comparison-1")

    states = orchestrator.component_states(result.execution_id)
    assert states["analysis:statistical"] == "succeeded"

    with session_factory() as session:
        analyses = list(
            session.scalars(
                select(Analysis).where(
                    Analysis.analysis_type == "evaluation_run_comparison"
                )
            )
        )
        differentials = list(session.scalars(select(DifferentialAnalysis)))

    assert len(analyses) == 1
    assert len(differentials) == 1

    analysis = analyses[0]
    differential = differentials[0]

    assert differential.analysis_id == analysis.analysis_id
    compared_versions = {
        differential.baseline_evaluation_run_id,
        differential.candidate_evaluation_run_id,
    }
    with session_factory() as session:
        version_by_run = {
            row.evaluation_run_id: row.agent_version_id
            for row in session.scalars(select(EvaluationRun))
        }

    assert {version_by_run[run_id] for run_id in compared_versions} == {
        BASELINE_VERSION,
        CANDIDATE_VERSION,
    }

    # The persisted comparison is the full statistical payload, not a summary
    # string: metric statuses, effect sizes and p-values survive the round trip.
    comparison = analysis.metrics["comparison"]
    metrics = comparison["metrics"]
    assert metrics
    assert differential.metric_deltas

    allowed = {
        "improved",
        "regressed",
        "no_clear_difference",
        "insufficient_evidence",
    }
    for metric in metrics:
        assert metric["status"] in allowed
        if metric["status"] == "insufficient_evidence":
            assert metric["insufficient_evidence_reasons"]
        else:
            assert metric["difference_convention"] == "candidate_minus_baseline"

    assert differential.statistical_tests


def test_comparison_statuses_reach_the_component_outcome_and_rca_evidence(
    session_factory, seeded, plan
):
    orchestrator = make_orchestrator(session_factory, plan)

    result = orchestrator.run(plan, idempotency_key="comparison-2")

    with session_factory() as session:
        differential = session.scalars(select(DifferentialAnalysis)).one()

    # The stage's own record names the differential it produced, so the
    # completion barrier and RCA can reference persisted evidence by id.
    assert result.execution_id

    with session_factory() as session:
        state = session.scalars(
            select(EvaluationComponentState).where(
                EvaluationComponentState.component_id == "analysis:statistical"
            )
        ).one()

    assert state.status == "succeeded"
    assert state.result_ref.startswith("statistics:")
    assert any(
        reference.endswith(differential.differential_analysis_id)
        for reference in (state.evidence_references or ())
    )


def test_a_single_evaluation_run_produces_no_comparison(
    session_factory, seeded, plan
):
    with session_factory() as session:
        session.add(
            _evaluation_run("erun-only", BASELINE_VERSION, DATASET_VERSION_ID)
        )

    outcome = StatisticalStage(session_factory).run(
        StageContext(
            plan=plan,
            execution_id="exec-solo",
            evaluation_run_ids=("erun-only",),
            agent_id=AGENT_ID,
        ),
        {},
    )

    assert outcome.status is ComponentStatus.SUCCEEDED_NO_FINDINGS
    assert outcome.attributes["comparison_attempted"] is False
    assert "fewer than two evaluation runs" in " ".join(
        outcome.attributes["comparison_limitations"]
    )

    with session_factory() as session:
        assert list(session.scalars(select(Analysis))) == []
        assert list(session.scalars(select(DifferentialAnalysis))) == []


def test_runs_without_dataset_lineage_are_not_compared(
    session_factory, seeded, plan
):
    with session_factory() as session:
        session.add(_evaluation_run("erun-base", BASELINE_VERSION, None))
        session.add(
            _evaluation_run("erun-cand", CANDIDATE_VERSION, DATASET_VERSION_ID)
        )

    outcome = StatisticalStage(session_factory).run(
        StageContext(
            plan=plan,
            execution_id="exec-lineage",
            evaluation_run_ids=("erun-base", "erun-cand"),
            agent_id=AGENT_ID,
        ),
        {},
    )

    # Descriptive summaries still exist; the comparison does not, and the
    # reason is recorded rather than reported as "no difference".
    assert outcome.status is ComponentStatus.SUCCEEDED_NO_FINDINGS
    assert outcome.attributes["comparison_attempted"] is False
    assert "dataset version lineage" in " ".join(
        outcome.attributes["comparison_limitations"]
    )

    with session_factory() as session:
        assert list(session.scalars(select(DifferentialAnalysis))) == []


def test_an_incomplete_evaluation_run_is_not_compared(
    session_factory, seeded, plan
):
    with session_factory() as session:
        session.add(
            _evaluation_run("erun-base", BASELINE_VERSION, DATASET_VERSION_ID)
        )
        running = _evaluation_run(
            "erun-cand", CANDIDATE_VERSION, DATASET_VERSION_ID
        )
        running.status = "running"
        session.add(running)

    outcome = StatisticalStage(session_factory).run(
        StageContext(
            plan=plan,
            execution_id="exec-running",
            evaluation_run_ids=("erun-base", "erun-cand"),
            agent_id=AGENT_ID,
        ),
        {},
    )

    assert outcome.attributes["comparison_attempted"] is False
    assert "only completed runs are comparable" in " ".join(
        outcome.attributes["comparison_limitations"]
    )

    with session_factory() as session:
        assert list(session.scalars(select(DifferentialAnalysis))) == []
