"""Task 1.1 — a registered agent version starts an evaluation by itself.

These tests exercise the real polling trigger, the real change analyzer, the
real planner, the real orchestrator and the real release service. The only
substituted part is the ``PlanExecutor``: this repository has no production
executor (there is no model provider in the test environment), so the scripted
``FixtureAgentExecutor`` runs the cases. Everything downstream of it — persisted
evaluation runs, results, the barrier, the decision — is production code.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ai_eval_platform.api.main import app
from ai_eval_platform.orchestration.change_trigger import (
    ACTION_ALREADY_EVALUATED,
    ACTION_EVALUATED,
    ACTION_FAILED,
    ACTION_NO_CHANGE,
    ACTION_REFUSED,
    ACTION_RESUMED,
    ChangeTrigger,
    ChangeTriggerScheduler,
    build_change_trigger,
    register_change_trigger_factory,
)
from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.evaluation.domain import (
    EvaluationMeasurement,
    EvaluationStatus,
)
from ai_eval_platform.evaluation.plan_executor import (
    AgentAnswer,
    default_evaluators,
)
from ai_eval_platform.planning.artifact_registry import record_version_artifacts
from ai_eval_platform.planning.domain import DatasetDescriptor
from ai_eval_platform.planning.strategies import AGENTIC_RAG_REQUIREMENT_METRICS
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedEvaluationPlan,
    PersistedPlanExecution,
    Run,
)

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
    with_declared_retrieval_sources,
)

AGENT_ID = "agent-trigger"
DATASET_ID = "ds-trigger"
DATASET_VERSION_ID = "ds-trigger-1"
BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _add_version(
    session_factory,
    version: str,
    *,
    agent_id: str = AGENT_ID,
    prompt_version: str | None = None,
    code_hash: str | None = None,
    config: dict | None = None,
    offset: int = 0,
) -> str:
    agent_version_id = f"{agent_id}-{version}"

    with session_factory() as session:
        session.add(
            AgentVersion(
                agent_version_id=agent_version_id,
                agent_id=agent_id,
                # The scripted executor resolves a version by its id, so the
                # label and the id are the same string here.
                version=agent_version_id,
                prompt_version=prompt_version,
                code_hash=code_hash,
                config=config or {},
                created_at=BASE_TIME + timedelta(seconds=offset),
            )
        )

    return agent_version_id


@pytest.fixture()
def seeded(session_factory):
    """The agent identity and the dataset rows a plan needs to be executable."""
    with session_factory() as session:
        session.add(
            Agent(
                agent_id=AGENT_ID,
                name="Trigger Agent",
                metadata_json={
                    "agent_type": "agentic_rag",
                    "capabilities": ["retrieval", "grounding"],
                },
            )
        )
        session.add(Dataset(dataset_id=DATASET_ID, name="Trigger Set"))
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
                case_id="tc-1",
                dataset_version_id=DATASET_VERSION_ID,
                external_case_id="q1",
                question="What is 2 + 2?",
                expected_answer="4",
            )
        )
        session.add(
            EvaluationCase(
                case_id="tc-2",
                dataset_version_id=DATASET_VERSION_ID,
                external_case_id="q2",
                question="What is 3 + 3?",
                expected_answer="6",
            )
        )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)

    return True


#: Every requirement type the canonical strategy can declare, so a dataset can
#: cover whatever a given change happens to require.
COVERED_REQUIREMENT_TYPES = frozenset(AGENTIC_RAG_REQUIREMENT_METRICS)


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


class _SignallingTrigger(ChangeTrigger):
    """Signals the test thread once a poll has produced outcomes.

    The test thread must not query the database while the worker thread is
    mid-transaction: the in-memory SQLite store is one shared connection, so a
    read there could observe (or disturb) uncommitted work. Waiting on an event
    keeps the assertion outside the worker's transaction.
    """

    def __init__(self, *args, signal: threading.Event, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._signal = signal

    def poll_once(self):
        report = super().poll_once()

        if report.outcomes:
            self._signal.set()

        return report


def make_trigger(
    session_factory, *, executor=None, signal: threading.Event | None = None
) -> ChangeTrigger:
    dataset = _dataset_descriptor()
    factory = _SignallingTrigger if signal is not None else ChangeTrigger
    extra = {"signal": signal} if signal is not None else {}

    return factory(
        session_factory,
        executor or FixtureAgentExecutor(),
        datasets=(dataset,),
        **extra,
    )


def _register_changed_pair(session_factory) -> None:
    """Two versions where only ``prompt_version`` differs, with two readable
    sources so the analysis can call its own completeness ``complete``."""
    config = {"retriever": {"type": "faiss"}}
    _add_version(
        session_factory,
        "v1",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=0,
    )
    _add_version(
        session_factory,
        "v2",
        prompt_version="p2",
        code_hash="code-1",
        config=config,
        offset=1,
    )


def test_new_version_with_detectable_change_is_evaluated_without_manual_call(
    session_factory, seeded
):
    _register_changed_pair(session_factory)

    report = make_trigger(session_factory).poll_once()

    assert report.scanned == 1
    [outcome] = report.outcomes

    assert outcome.action == ACTION_EVALUATED, outcome.reason
    assert outcome.from_agent_version_id == f"{AGENT_ID}-v1"
    assert outcome.to_agent_version_id == f"{AGENT_ID}-v2"
    assert outcome.plan_id is not None
    assert outcome.execution_id is not None
    assert outcome.decision_outcome is not None

    assert _count(session_factory, PersistedEvaluationPlan) == 1
    assert _count(session_factory, PersistedPlanExecution) == 1

    with session_factory() as session:
        execution = session.scalar(select(PersistedPlanExecution))

    assert execution.status == "completed"
    assert execution.evaluation_run_ids
    assert execution.idempotency_key == f"change-trigger:{AGENT_ID}-v2"


def test_version_without_observable_change_does_not_trigger_evaluation(
    session_factory, seeded
):
    config = {"retriever": {"type": "faiss"}, "chunk_size": 512}

    _add_version(
        session_factory,
        "v1",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=0,
    )
    _add_version(
        session_factory,
        "v2",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=1,
    )

    report = make_trigger(session_factory).poll_once()

    [outcome] = report.outcomes

    assert outcome.action == ACTION_NO_CHANGE, outcome.reason
    assert _count(session_factory, PersistedEvaluationPlan) == 0
    assert _count(session_factory, PersistedPlanExecution) == 0


def test_version_without_declared_agent_type_is_refused(session_factory):
    with session_factory() as session:
        session.add(Agent(agent_id="agent-untyped", name="Untyped Agent"))

    config = {"retriever": {"type": "faiss"}}
    _add_version(
        session_factory,
        "v1",
        agent_id="agent-untyped",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=0,
    )
    _add_version(
        session_factory,
        "v2",
        agent_id="agent-untyped",
        prompt_version="p2",
        code_hash="code-1",
        config=config,
        offset=1,
    )

    report = make_trigger(session_factory).poll_once()

    [outcome] = report.outcomes

    assert outcome.action == ACTION_REFUSED
    assert "agent_type" in (outcome.reason or "")
    assert _count(session_factory, PersistedEvaluationPlan) == 0


def test_repeated_polling_does_not_create_duplicate_evaluations(
    session_factory, seeded
):
    _register_changed_pair(session_factory)

    trigger = make_trigger(session_factory)

    first = trigger.poll_once()
    second = trigger.poll_once()

    assert [item.action for item in first.outcomes] == [ACTION_EVALUATED]
    assert [item.action for item in second.outcomes] == [ACTION_ALREADY_EVALUATED]

    assert _count(session_factory, PersistedEvaluationPlan) == 1
    assert _count(session_factory, PersistedPlanExecution) == 1


def test_a_fresh_trigger_after_restart_neither_duplicates_nor_forgets_work(
    session_factory, seeded
):
    _register_changed_pair(session_factory)
    make_trigger(session_factory).poll_once()

    # A restart is a new instance against the same database: no cursor exists to
    # lose, so the completed work is recognised instead of re-executed.
    report = make_trigger(session_factory).poll_once()

    assert [item.action for item in report.outcomes] == [ACTION_ALREADY_EVALUATED]
    assert _count(session_factory, PersistedPlanExecution) == 1


class FailOnceExecutor:
    """A real executor that fails its first attempt of every execution."""

    def __init__(self, failures: int = 1) -> None:
        self.failures = failures
        self._inner = FixtureAgentExecutor()

    def execute(self, *, plan, execution_id, session_factory):
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("scripted executor failure")
        return self._inner.execute(
            plan=plan,
            execution_id=execution_id,
            session_factory=session_factory,
        )


def test_a_failed_attempt_is_recorded_and_retried_safely(session_factory, seeded):
    _register_changed_pair(session_factory)

    failed = make_trigger(session_factory, executor=FailOnceExecutor()).poll_once()

    assert [item.action for item in failed.outcomes] == [ACTION_FAILED]
    assert _count(session_factory, PersistedPlanExecution) == 1

    with session_factory() as session:
        execution = session.scalar(select(PersistedPlanExecution))

    assert execution.status == "failed"
    assert "scripted executor failure" in (execution.error_message or "")

    retried = make_trigger(session_factory).poll_once()

    assert [item.action for item in retried.outcomes] == [ACTION_RESUMED]
    assert _count(session_factory, PersistedPlanExecution) == 1

    with session_factory() as session:
        execution = session.scalar(select(PersistedPlanExecution))

    assert execution.status == "completed"
    assert execution.error_message is None


def test_the_scheduler_evaluates_within_the_thirty_second_budget(
    session_factory, seeded
):
    config = {"retriever": {"type": "faiss"}}
    _add_version(
        session_factory,
        "v1",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=0,
    )

    done = threading.Event()
    scheduler = ChangeTriggerScheduler(
        make_trigger(session_factory, signal=done), interval_seconds=0.2
    )
    started = time.monotonic()
    scheduler.start()

    try:
        _add_version(
            session_factory,
            "v2",
            prompt_version="p2",
            code_hash="code-1",
            config=config,
            offset=1,
        )

        assert done.wait(10), "the scheduler did not poll the new version in time"
    finally:
        scheduler.stop()

    elapsed = time.monotonic() - started

    assert scheduler.running is False
    assert _count(session_factory, PersistedEvaluationPlan) == 1
    assert _count(session_factory, PersistedPlanExecution) == 1
    assert elapsed < 30, f"registration to persisted execution took {elapsed:.1f}s"


def test_the_application_lifespan_does_not_start_the_trigger(
    session_factory, seeded, monkeypatch
):
    called = threading.Event()
    trigger = make_trigger(session_factory, signal=called)
    register_change_trigger_factory(lambda: trigger)
    monkeypatch.setenv("AI_EVAL_CHANGE_TRIGGER", "1")
    monkeypatch.setenv("AI_EVAL_CHANGE_TRIGGER_INTERVAL_SECONDS", "0.2")

    try:
        with TestClient(app):
            _register_changed_pair(session_factory)

            assert not called.wait(1.0), (
                "the API lifespan started the change trigger"
            )
    finally:
        register_change_trigger_factory(None)

    assert _count(session_factory, PersistedEvaluationPlan) == 0
    assert _count(session_factory, PersistedPlanExecution) == 0


def test_an_enabled_but_unwired_trigger_is_not_started(monkeypatch):
    from ai_eval_platform.orchestration.change_trigger import (
        start_change_trigger_from_environment,
    )

    register_change_trigger_factory(None)
    monkeypatch.setenv("AI_EVAL_CHANGE_TRIGGER", "1")

    assert start_change_trigger_from_environment() is None


def test_the_trigger_is_disabled_by_default(monkeypatch):
    from ai_eval_platform.orchestration.change_trigger import (
        start_change_trigger_from_environment,
    )

    monkeypatch.delenv("AI_EVAL_CHANGE_TRIGGER", raising=False)
    register_change_trigger_factory(lambda: None)  # never called

    try:
        assert start_change_trigger_from_environment() is None
    finally:
        register_change_trigger_factory(None)


class _StubMetricEvaluator:
    """Stands in for an evaluator that needs an engine (LLM judge)."""

    def __init__(self, metric_name: str) -> None:
        self.metric_name = metric_name

    def evaluate(self, target):
        output = target.context.output
        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=(
                EvaluationStatus.SUCCESS if output else EvaluationStatus.UNAVAILABLE
            ),
            score=1.0 if output else None,
            passed=True if output else None,
        )


class _AnsweringInvoker:
    """A real ``AgentInvoker``: the answer comes from the agent, not a script."""

    ANSWERS = {"What is 2 + 2?": "4", "What is 3 + 3?": "6"}

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def invoke(self, *, agent_id, agent_version_id, agent_version, question):
        self.calls.append((agent_version_id, question))

        if self.fail:
            raise RuntimeError("agent endpoint unavailable")

        return AgentAnswer(
            content=self.ANSWERS.get(question),
            latency_ms=90,
            model_name="test-model",
            model_provider="test-provider",
            context_resources=("doc-1",),
            citations=("doc-1",),
        )


def test_the_production_executor_asks_the_agent_instead_of_scripting_it(
    session_factory, seeded
):
    _register_changed_pair(session_factory)

    invoker = _AnsweringInvoker()
    trigger = build_change_trigger(
        session_factory,
        invoker,
        datasets=(_dataset_descriptor(),),
        evaluators=with_declared_retrieval_sources(
            default_evaluators(), expected=("doc-1",)
        )
        + (_StubMetricEvaluator("groundedness"),),
    )

    report = trigger.poll_once()

    [outcome] = report.outcomes

    assert outcome.action == ACTION_EVALUATED, outcome.reason
    assert len(invoker.calls) == 4  # 2 versions x 2 cases

    with session_factory() as session:
        runs = list(session.scalars(select(Run)))  # noqa: F821

    assert {row.final_answer for row in runs} == {"4", "6"}
    assert {row.status for row in runs} == {"completed"}
    assert _count(session_factory, PersistedPlanExecution) == 1


def _register_content_only_pair(
    session_factory, before: str, after: str
) -> None:
    """Two versions whose every label is identical; only prompt content differs."""
    config = {"retriever": {"type": "faiss"}}
    from_version = _add_version(
        session_factory,
        "v1",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=0,
    )
    to_version = _add_version(
        session_factory,
        "v2",
        prompt_version="p1",
        code_hash="code-1",
        config=config,
        offset=1,
    )

    record_version_artifacts(
        session_factory,
        agent_version_id=from_version,
        artifacts={"system_prompt": before},
    )
    record_version_artifacts(
        session_factory,
        agent_version_id=to_version,
        artifacts={"system_prompt": after},
    )


def test_a_prompt_rewrite_without_a_version_bump_triggers_the_evaluation(
    session_factory, seeded
):
    _register_content_only_pair(
        session_factory,
        "Answer with a number.",
        "Answer with a number and cite the source.",
    )

    report = make_trigger(session_factory).poll_once()

    [outcome] = report.outcomes

    assert outcome.action == ACTION_EVALUATED, outcome.reason
    assert _count(session_factory, PersistedEvaluationPlan) == 1
    assert _count(session_factory, PersistedPlanExecution) == 1

    with session_factory() as session:
        plan_row = session.scalar(select(PersistedEvaluationPlan))

    assert plan_row.plan_payload["change_completeness"] == "complete"


def test_identical_artifact_content_does_not_trigger_an_evaluation(
    session_factory, seeded
):
    _register_content_only_pair(
        session_factory,
        "Answer with a number.",
        "Answer with a number.",
    )

    report = make_trigger(session_factory).poll_once()

    [outcome] = report.outcomes

    assert outcome.action == ACTION_NO_CHANGE, outcome.reason
    assert _count(session_factory, PersistedEvaluationPlan) == 0
    assert _count(session_factory, PersistedPlanExecution) == 0
