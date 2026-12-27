"""The production ``PlanExecutor``: real invocation, real persistence, measure."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from ai_eval_platform.datasets.lifecycle import (
    compute_content_hash,
    finalize_dataset_version,
)
from ai_eval_platform.evaluation.domain import (
    EvaluationMeasurement,
    EvaluationStatus,
    measurement_status,
)
from ai_eval_platform.evaluation.errors import (
    EvaluationConfigurationError,
    EvaluationExecutionError,
)
from ai_eval_platform.evaluation.evaluators.exact_match import ExactMatchEvaluator
from ai_eval_platform.evaluation.metrics import RESOLVABLE_METRIC_NAMES
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    AgentToolCall,
    EvaluationPlanExecutor,
    capability_report,
    default_evaluators,
)
from ai_eval_platform.planning import (
    AgentDescriptor,
    DatasetDescriptor,
    EvaluationPlanner,
)
from ai_eval_platform.planning.planner import PlanRequest
from ai_eval_platform.planning.strategies import (
    AGENTIC_RAG_REQUIREMENT_METRICS,
    AgenticRAGStrategy,
    StrategyRegistry,
)
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    EvaluationResult,
    EvaluationRun,
    Event,
    Run,
)

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    build_changes,
    engine,
    session_factory,
)

AGENT_ID = "agent-1"
DATASET_ID = "ds"
DATASET_VERSION_ID = "ds-1"

COVERED_REQUIREMENT_TYPES = frozenset(AGENTIC_RAG_REQUIREMENT_METRICS)


class RecordingInvoker:
    """A real ``AgentInvoker`` that records what it was asked."""

    def __init__(self, answers=None, *, fail: bool = False) -> None:
        self.answers = answers or {
            "What is 2 + 2?": "4",
            "What is 3 + 3?": "6",
        }
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append((agent_version_id, question))

        if self.fail:
            raise RuntimeError("agent endpoint timed out")

        return AgentAnswer(
            content=self.answers.get(question, "unknown"),
            latency_ms=120,
            model_name="test-model",
            model_version="2026-01",
            model_provider="test-provider",
            input_tokens=40,
            output_tokens=12,
            tool_calls=(
                AgentToolCall(
                    name="search",
                    arguments={"q": question},
                    result="ok",
                    latency_ms=15,
                ),
            ),
            context_resources=("doc-1",),
        )


class StubEvaluator:
    """Stands in for an evaluator that needs an engine (judge / embeddings)."""

    def __init__(
        self, metric_name: str, implementation_version: str = "test-stub/1"
    ) -> None:
        self.metric_name = metric_name
        self.implementation_version = implementation_version

    @property
    def manifest(self):
        from ai_eval_platform.evaluation.manifest import EvaluatorManifest

        return EvaluatorManifest(
            metric_name=self.metric_name,
            implementation_version=self.implementation_version,
            engine_kind="deterministic",
            output_schema_version="test-stub-score/1",
        )

    def evaluate(self, target):
        output = target.context.output
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=(
                EvaluationStatus.SUCCESS
                if output
                else EvaluationStatus.UNAVAILABLE
            ),
            score=1.0 if output else None,
            passed=True if output else None,
        )


def _dataset_descriptor() -> DatasetDescriptor:
    return DatasetDescriptor(
        dataset_version_id=DATASET_VERSION_ID,
        dataset_id=DATASET_ID,
        capabilities_covered=frozenset({"retrieval", "grounding"}),
        requirement_types_covered=COVERED_REQUIREMENT_TYPES,
        quality_status="validated",
        validation_evidence_refs=("ev-1",),
        is_active=True,
        metrics_covered=frozenset(
            metric
            for requirement_type in COVERED_REQUIREMENT_TYPES
            for metric in AGENTIC_RAG_REQUIREMENT_METRICS.get(
                requirement_type, ()
            )
        ),
    )


@pytest.fixture()
def seeded(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Executor Agent"))
        session.add(
            AgentVersion(
                agent_version_id=BASELINE_VERSION,
                agent_id=AGENT_ID,
                version=BASELINE_VERSION,
            )
        )
        session.add(
            AgentVersion(
                agent_version_id=CANDIDATE_VERSION,
                agent_id=AGENT_ID,
                version=CANDIDATE_VERSION,
            )
        )
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=2,
            )
        )
        session.add(
            EvaluationCase(
                case_id="case-1",
                dataset_version_id=DATASET_VERSION_ID,
                external_case_id="q1",
                question="What is 2 + 2?",
                expected_answer="4",
            )
        )
        session.add(
            EvaluationCase(
                case_id="case-2",
                dataset_version_id=DATASET_VERSION_ID,
                external_case_id="q2",
                question="What is 3 + 3?",
                expected_answer="6",
            )
        )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)

    return True


@pytest.fixture()
def plan(seeded):
    planner = EvaluationPlanner(StrategyRegistry([AgenticRAGStrategy()]))

    return planner.plan(
        PlanRequest(
            agent=AgentDescriptor(
                agent_id=AGENT_ID,
                agent_type="agentic_rag",
                capabilities=frozenset({"retrieval", "grounding"}),
            ),
            changes=build_changes(),
            datasets=[_dataset_descriptor()],
        )
    )


def declared_metrics(plan) -> set[str]:
    return {
        metric
        for requirement in plan.requirements
        for metric in requirement.required_metrics
    }


def executor_for(plan, invoker) -> EvaluationPlanExecutor:
    configured = {evaluator.metric_name for evaluator in default_evaluators()}
    extra = tuple(
        StubEvaluator(metric)
        for metric in sorted(declared_metrics(plan) - configured)
    )

    return EvaluationPlanExecutor(
        invoker=invoker,
        evaluators=default_evaluators() + extra,
    )


def test_every_case_becomes_a_persisted_run_event_and_result(
    session_factory, plan
):
    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)

    run_ids = executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    assert len(run_ids) == 2  # baseline and candidate
    assert len(invoker.calls) == 4  # 2 versions x 2 cases

    with session_factory() as session:
        evaluation_runs = list(session.scalars(select(EvaluationRun)))

    assert {row.status for row in evaluation_runs} == {"completed"}
    assert all(row.total_cases == 2 for row in evaluation_runs)
    # This plan declares ``citation``, and the scripted answer carries retrieved
    # context but no citations. The metric is therefore unavailable, and a case
    # with an unusable required measurement is not a passed case: it is
    # unmeasured evidence.
    assert all(row.passed_cases == 0 for row in evaluation_runs)
    assert all(
        row.metrics["case_counts"]["unmeasured"] == 2
        for row in evaluation_runs
    )

    with session_factory() as session:
        runs = list(session.scalars(select(Run)))
        events = list(session.scalars(select(Event)))
        results = list(session.scalars(select(EvaluationResult)))

    assert len(runs) == 4
    assert {row.status for row in runs} == {"completed"}
    assert {row.final_answer for row in runs} == {"4", "6"}
    assert all(
        row.metadata_json["evaluation_execution_id"] == "exec-1" for row in runs
    )

    assert {row.run_id for row in events} == {row.run_id for row in runs}
    assert any(row.event_type == "answer_generated" for row in events)

    assert results
    assert all(row.passed for row in results if row.metric_name == "exact_match")


def test_metrics_are_taken_from_the_plan(session_factory, plan):
    executor = executor_for(plan, RecordingInvoker())

    executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    with session_factory() as session:
        metrics = {
            row.metric_name
            for row in session.scalars(select(EvaluationResult))
        }

    assert metrics == declared_metrics(plan)


def test_resume_reuses_completed_runs_instead_of_asking_again(
    session_factory, plan
):
    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)

    first = executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    second = executor.resume(
        plan=plan,
        execution_id="exec-1",
        session_factory=session_factory,
        evaluation_run_ids=first,
    )

    assert second == first
    assert len(invoker.calls) == calls_after_first

    with session_factory() as session:
        assert len(list(session.scalars(select(EvaluationRun)))) == 2


def test_a_failing_invocation_fails_the_evaluation_run(session_factory, plan):
    executor = executor_for(plan, RecordingInvoker(fail=True))

    with pytest.raises(RuntimeError):
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    with session_factory() as session:
        evaluation_runs = list(session.scalars(select(EvaluationRun)))
        results = list(session.scalars(select(EvaluationResult)))

    assert [row.status for row in evaluation_runs] == ["failed"]
    assert results == []


def test_a_draft_dataset_is_rejected_before_the_agent_is_invoked(
    session_factory, plan
):
    with session_factory() as session:
        version = session.get(DatasetVersion, DATASET_VERSION_ID)
        version.metadata_json = {
            **version.metadata_json,
            "dataset_lifecycle": "draft",
        }

    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)

    with pytest.raises(EvaluationExecutionError, match="finalized"):
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert invoker.calls == []

    with session_factory() as session:
        assert list(session.scalars(select(EvaluationRun))) == []


def test_a_content_hash_mismatch_is_rejected_before_invocation(
    session_factory, plan
):
    with session_factory() as session:
        session.get(DatasetVersion, DATASET_VERSION_ID).content_hash = "0" * 64

    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)

    with pytest.raises(EvaluationExecutionError, match="content hash"):
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert invoker.calls == []


def test_a_declared_count_larger_than_the_stored_rows_fails_the_run(
    session_factory, plan
):
    """Missing cases must fail the run, not look like a smaller complete set."""
    with session_factory() as session:
        session.get(DatasetVersion, DATASET_VERSION_ID).case_count = 3

    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)

    with pytest.raises(EvaluationExecutionError, match="declares 3 case"):
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert invoker.calls == []

    with session_factory() as session:
        evaluation_runs = list(session.scalars(select(EvaluationRun)))

    assert [row.status for row in evaluation_runs] == ["failed"]


def test_a_dataset_beyond_the_former_page_limit_is_fully_evaluated(
    session_factory, plan
):
    """Every case above the old 1000-row cap is invoked and persisted."""
    with session_factory() as session:
        session.get(DatasetVersion, DATASET_VERSION_ID).case_count = 1001
        session.add_all(
            EvaluationCase(
                case_id=f"case-{index:04d}",
                dataset_version_id=DATASET_VERSION_ID,
                external_case_id=f"q{index}",
                question=f"Question {index}?",
                expected_answer=str(index),
            )
            for index in range(3, 1002)
        )
        session.flush()
        dataset_version = session.get(DatasetVersion, DATASET_VERSION_ID)
        dataset_version.content_hash = compute_content_hash(
            session.scalars(
                select(EvaluationCase).where(
                    EvaluationCase.dataset_version_id
                    == DATASET_VERSION_ID
                )
            )
        )

    one_version_plan = plan.model_copy(
        update={"from_agent_version_id": plan.to_agent_version_id}
    )
    invoker = RecordingInvoker()
    executor = executor_for(one_version_plan, invoker)

    run_ids = executor.execute(
        plan=one_version_plan,
        execution_id="exec-large",
        session_factory=session_factory,
    )

    assert len(run_ids) == 1
    assert len(invoker.calls) == 1001

    with session_factory() as session:
        run = session.get(EvaluationRun, run_ids[0])
        exact_match_rows = session.scalar(
            select(func.count())
            .select_from(EvaluationResult)
            .where(
                EvaluationResult.evaluation_run_id == run_ids[0],
                EvaluationResult.metric_name == "exact_match",
            )
        )

    assert run.status == "completed"
    assert run.total_cases == 1001
    assert exact_match_rows == 1001


# -- capability diagnostics ---------------------------------------------
#
# A deployment must be able to see, before running anything, which metrics it
# can measure and why the rest cannot be. "Configured" is not "measured": the
# report describes wiring, and the only proof a metric was measured is a
# persisted result row that succeeded.


def test_the_default_deployment_reports_what_it_cannot_measure() -> None:
    report = capability_report(default_evaluators())

    assert report.available == {
        "answer_text",
        "citation",
        "exact_match",
        "expected_actions",
        "latency",
        "retrieval",
        "tool_usage",
    }
    assert report.unavailable == {"claim_support", "groundedness", "semantic_similarity"}

    # The reason names the missing engine instead of "not configured".
    assert "judge engine" in (report.explain("groundedness") or "")
    assert "embedding engine" in (report.explain("semantic_similarity") or "")
    # An available metric needs no excuse.
    assert report.explain("exact_match") is None


def test_capability_report_covers_the_whole_registered_vocabulary() -> None:
    report = capability_report(default_evaluators())

    assert {
        item.metric_name for item in report.capabilities
    } >= RESOLVABLE_METRIC_NAMES
    assert report.available | report.unavailable == RESOLVABLE_METRIC_NAMES
    assert report.missing(["groundedness", "exact_match"]) == ("groundedness",)


def test_the_executor_exposes_its_own_capabilities() -> None:
    executor = EvaluationPlanExecutor(
        invoker=RecordingInvoker(), evaluators=(ExactMatchEvaluator(),)
    )

    report = executor.capabilities

    assert report.available == {"exact_match"}
    assert "judge engine" in (report.explain("groundedness") or "")


def test_an_unavailable_metric_is_refused_with_its_reason(
    session_factory, plan
):
    """The refusal must explain *why*, before any evaluation work happens."""
    executor = EvaluationPlanExecutor(
        invoker=RecordingInvoker(),
        evaluators=default_evaluators(),
    )

    with pytest.raises(EvaluationConfigurationError) as excinfo:
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    message = str(excinfo.value)
    assert "groundedness" in message
    assert "judge engine" in message

    with session_factory() as session:
        assert list(session.scalars(select(EvaluationRun))) == []
        assert list(session.scalars(select(Run))) == []


def test_configured_is_not_the_same_as_measured(session_factory, plan):
    """An evaluator that is configured can still establish nothing.

    ``capabilities`` says the metric is available (an evaluator exists for it);
    the persisted rows say whether it actually measured anything. The two
    facts must not be collapsed: the first is wiring, the second is evidence.
    """

    class UnavailableEvaluator(StubEvaluator):
        def evaluate(self, target):
            return EvaluationMeasurement(
                metric_name=self.metric_name,
                status=EvaluationStatus.UNAVAILABLE,
                feedback="engine returned nothing",
            )

    executor = EvaluationPlanExecutor(
        invoker=RecordingInvoker(),
        evaluators=tuple(
            UnavailableEvaluator(metric)
            for metric in sorted(declared_metrics(plan))
        ),
    )

    assert executor.capabilities.available == declared_metrics(plan)

    executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    with session_factory() as session:
        results = list(session.scalars(select(EvaluationResult)))

    assert results
    assert {measurement_status(row.metrics) for row in results} == {
        EvaluationStatus.UNAVAILABLE
    }
    assert not any(measurement_status(row.metrics) is EvaluationStatus.SUCCESS
                   for row in results)


def test_a_required_metric_the_executor_cannot_produce_is_refused(
    session_factory, plan
):
    executor = EvaluationPlanExecutor(
        invoker=RecordingInvoker(),
        evaluators=(ExactMatchEvaluator(),),
    )

    with pytest.raises(EvaluationConfigurationError) as excinfo:
        executor.execute(
            plan=plan, execution_id="exec-1", session_factory=session_factory
        )

    assert "cannot produce" in str(excinfo.value)

    with session_factory() as session:
        assert list(session.scalars(select(EvaluationRun))) == []


def test_executor_records_the_bumped_evaluator_version(session_factory, plan):
    executor_for(plan, RecordingInvoker()).execute(
        plan=plan,
        execution_id="exec-1",
        session_factory=session_factory,
    )

    with session_factory() as session:
        versions = {
            row.evaluator_version
            for row in session.scalars(select(EvaluationRun))
        }

    assert versions == {"plan-executor-1.1"}


def _executor_with_stub_version(plan, invoker, implementation_version):
    configured = {evaluator.metric_name for evaluator in default_evaluators()}
    extra = tuple(
        StubEvaluator(metric, implementation_version=implementation_version)
        for metric in sorted(declared_metrics(plan) - configured)
    )

    return EvaluationPlanExecutor(
        invoker=invoker,
        evaluators=default_evaluators() + extra,
    )


def _evaluation_run_count(session_factory) -> int:
    with session_factory() as session:
        return len(list(session.scalars(select(EvaluationRun))))


def test_resume_does_not_reuse_another_executions_run_under_a_different_evaluator_set(
    session_factory, plan
):
    invoker = RecordingInvoker()
    first = _executor_with_stub_version(plan, invoker, "test-stub/1").execute(
        plan=plan, execution_id="exec-a", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    second = _executor_with_stub_version(plan, invoker, "test-stub/2").resume(
        plan=plan,
        execution_id="exec-b",
        session_factory=session_factory,
        evaluation_run_ids=(),
    )

    assert set(second).isdisjoint(first)
    assert len(invoker.calls) == calls_after_first * 2
    assert _evaluation_run_count(session_factory) == 4


def test_resume_does_not_reuse_a_listed_run_under_a_different_evaluator_set(
    session_factory, plan
):
    invoker = RecordingInvoker()
    first = _executor_with_stub_version(plan, invoker, "test-stub/1").execute(
        plan=plan, execution_id="exec-a", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    second = _executor_with_stub_version(plan, invoker, "test-stub/2").resume(
        plan=plan,
        execution_id="exec-a",
        session_factory=session_factory,
        evaluation_run_ids=first,
    )

    assert set(second).isdisjoint(first)
    assert len(invoker.calls) == calls_after_first * 2
    assert _evaluation_run_count(session_factory) == 4


def test_resume_with_no_resumable_run_ids_never_reuses(session_factory, plan):
    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)
    first = executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    second = executor.resume(
        plan=plan,
        execution_id="exec-1",
        session_factory=session_factory,
        evaluation_run_ids=(),
    )

    assert set(second).isdisjoint(first)
    assert len(invoker.calls) == calls_after_first * 2
    assert _evaluation_run_count(session_factory) == 4


def test_resume_reuses_this_executions_run_under_the_same_evaluator_set(
    session_factory, plan
):
    invoker = RecordingInvoker()
    first = _executor_with_stub_version(plan, invoker, "test-stub/1").execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    second = _executor_with_stub_version(plan, invoker, "test-stub/1").resume(
        plan=plan,
        execution_id="exec-1",
        session_factory=session_factory,
        evaluation_run_ids=first,
    )

    assert second == first
    assert len(invoker.calls) == calls_after_first

    with session_factory() as session:
        hashes = {
            row.evaluator_set_hash
            for row in session.scalars(select(EvaluationRun))
        }

    assert len(hashes) == 1
    assert None not in hashes


def test_resume_never_reuses_a_run_persisted_without_an_evaluator_set_hash(
    session_factory, plan
):
    invoker = RecordingInvoker()
    executor = executor_for(plan, invoker)
    first = executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    with session_factory() as session:
        for row in session.scalars(select(EvaluationRun)):
            row.evaluator_set_hash = None

    second = executor.resume(
        plan=plan,
        execution_id="exec-1",
        session_factory=session_factory,
        evaluation_run_ids=first,
    )

    assert set(second).isdisjoint(first)
    assert len(invoker.calls) == calls_after_first * 2


class UndeclaredStubEvaluator:
    def __init__(self, metric_name: str) -> None:
        self.metric_name = metric_name

    def evaluate(self, target):
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=EvaluationStatus.SUCCESS,
            score=1.0,
            passed=True,
        )


def test_resume_never_reuses_a_run_whose_evaluator_set_is_undeclared(
    session_factory, plan
):
    configured = {evaluator.metric_name for evaluator in default_evaluators()}
    invoker = RecordingInvoker()
    executor = EvaluationPlanExecutor(
        invoker=invoker,
        evaluators=default_evaluators()
        + tuple(
            UndeclaredStubEvaluator(metric)
            for metric in sorted(declared_metrics(plan) - configured)
        ),
    )
    first = executor.execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )
    calls_after_first = len(invoker.calls)

    second = executor.resume(
        plan=plan,
        execution_id="exec-1",
        session_factory=session_factory,
        evaluation_run_ids=first,
    )

    assert set(second).isdisjoint(first)
    assert len(invoker.calls) == calls_after_first * 2


def test_the_stored_evaluator_set_recomputes_the_evaluator_set_hash(
    session_factory, plan
):
    from ai_eval_platform.evaluation.manifest import evaluator_set_hash

    executor_for(plan, RecordingInvoker()).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    with session_factory() as session:
        rows = list(session.scalars(select(EvaluationRun)))

    assert rows
    for row in rows:
        composition = row.metrics["evaluator_set"]
        assert set(composition) == declared_metrics(plan)
        assert evaluator_set_hash(composition) == row.evaluator_set_hash
        assert row.status == "completed"


def test_every_result_names_a_persisted_manifest_of_its_runs_evaluator_set(
    session_factory, plan
):
    from ai_eval_platform.evaluation.manifest import content_hash
    from ai_eval_platform.storage.models import EvaluatorManifestRecord

    executor_for(plan, RecordingInvoker()).execute(
        plan=plan, execution_id="exec-1", session_factory=session_factory
    )

    with session_factory() as session:
        runs = {
            row.evaluation_run_id: row
            for row in session.scalars(select(EvaluationRun))
        }
        results = list(session.scalars(select(EvaluationResult)))
        manifests = {
            row.manifest_hash: row
            for row in session.scalars(select(EvaluatorManifestRecord))
        }

    assert results
    for result in results:
        composition = runs[result.evaluation_run_id].metrics["evaluator_set"]
        assert result.evaluator_manifest_hash == composition[result.metric_name]
        record = manifests[result.evaluator_manifest_hash]
        assert record.metric_name == result.metric_name
        assert content_hash(record.payload) == record.manifest_hash
