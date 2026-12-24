"""PostgreSQL integration tests for the release and deployment path.

Skipped automatically when ``DATABASE_URL`` is not configured, following the
convention of ``tests/storage/test_postgres_integration.py``::

    DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/ai_eval_storage_test

Run against a **scratch** database only: the fixture drops and recreates all
tables. These tests were NOT executed in the environment where Phase 5 was
developed (no ``DATABASE_URL``); see phase5_reliability_report.md.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from pydantic import BaseModel
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ai_eval_platform.datasets.lifecycle import finalize_dataset_version
from ai_eval_platform.monitoring.detectors.base import Detector, DetectorPolicy
from ai_eval_platform.monitoring.detectors.inputs import ScopedDetectorInput
from ai_eval_platform.monitoring.signals import (
    LatencyAnomalyPayload,
    Signal,
    SignalScope,
    SignalType,
)
from ai_eval_platform.orchestration import (
    DetectorBinding,
    OrchestrationRequirements,
    SignalDrivenOrchestrator,
    detector_component_id,
)

from ai_eval_platform.deployment import (
    DeploymentExecutor,
    HealthStatus,
    RecordingDeploymentTarget,
    StaticHealthProbe,
)
from ai_eval_platform.migrations import DEFAULT_MIGRATIONS_DIR
from ai_eval_platform.policy.engine import DEFAULT_RULES
from ai_eval_platform.release import (
    CompletionBarrierError,
    ReleaseEvaluationService,
    ReleaseExecutionError,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    Agent,
    AgentVersion,
    Base,
    Dataset,
    DatasetVersion,
    EvaluationCase,
    PersistedPlanExecution,
)
from ai_eval_platform.storage.repositories import DeploymentRepository

from tests.release.conftest import (
    AGENT_ID,
    BASELINE_VERSION,
    CANDIDATE_VERSION,
    DATASET_ID,
    DATASET_VERSION_ID,
    build_plan,
)
from tests.release.test_release_slice import correct_answers

DATABASE_URL = os.getenv("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="DATABASE_URL not configured; PostgreSQL integration tests skipped",
)

REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


def split_sql(script: str) -> list[str]:
    """Split a script into statements.

    Strips ``--`` line comments first (outside ``$$`` blocks), then splits on
    ``;`` while honouring single quotes and dollar-quoted bodies such as a
    ``DO $$ ... $$`` block.
    """
    lines: list[str] = []
    in_dollar_body = False

    for line in script.splitlines():
        if in_dollar_body:
            lines.append(line)
        else:
            comment_at = line.find("--")
            lines.append(line if comment_at == -1 else line[:comment_at])

        # Track dollar-quote blocks so their bodies are never commented out or
        # split on their internal semicolons.
        marker = line if in_dollar_body else line.split("--", 1)[0]
        markers = marker.count("$$")
        if markers:
            in_dollar_body = (
                markers % 2 == 1 if not in_dollar_body else markers % 2 == 0
            )

    body = "\n".join(lines)
    statements: list[str] = []
    buffer: list[str] = []
    index = 0
    in_single_quote = False
    in_dollar = False

    while index < len(body):
        char = body[index]

        if in_dollar:
            if body.startswith("$$", index):
                in_dollar = False
                buffer.append("$$")
                index += 2
                continue
            buffer.append(char)
            index += 1
            continue

        if in_single_quote:
            buffer.append(char)
            if char == "'":
                in_single_quote = False
            index += 1
            continue

        if char == "'":
            in_single_quote = True
            buffer.append(char)
            index += 1
            continue

        if body.startswith("$$", index):
            in_dollar = True
            buffer.append("$$")
            index += 2
            continue

        if char == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            index += 1
            continue

        buffer.append(char)
        index += 1

    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)

    return statements


@pytest.fixture(scope="module")
def pg_engine():
    engine = create_engine(DATABASE_URL, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    try:
        yield engine
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture()
def pg_session_factory(pg_engine):
    @contextmanager
    def factory():
        session = Session(pg_engine, expire_on_commit=False, autoflush=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    return factory


@pytest.fixture()
def pg_seeded(pg_session_factory, pg_engine):
    """Seed the agent, both versions, the dataset and ten cases.

    The module-level schema is shared, so every test starts from empty tables;
    otherwise the second test to use this fixture hits a duplicate key on
    ``agents_pkey`` (the SQLite suite never noticed because each test gets a
    fresh in-memory database).
    """
    table_list = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)

    with pg_engine.begin() as connection:
        connection.exec_driver_sql(
            f"TRUNCATE {table_list} RESTART IDENTITY CASCADE"
        )

    with pg_session_factory() as session:
        session.add(Agent(agent_id=AGENT_ID, name="Agent One"))
        for version_id in (BASELINE_VERSION, CANDIDATE_VERSION):
            session.add(
                AgentVersion(
                    agent_version_id=version_id,
                    agent_id=AGENT_ID,
                    version=version_id,
                )
            )
        session.add(Dataset(dataset_id=DATASET_ID, name="Golden Set"))
        session.add(
            DatasetVersion(
                dataset_version_id=DATASET_VERSION_ID,
                dataset_id=DATASET_ID,
                version="1",
                case_count=10,
            )
        )
        for case_id, external_id, question, answer in tuple(
            (f"case-{index}", f"q{index}", f"What is {index + 1} + {index + 1}?", str(2 * (index + 1)))
            for index in range(1, 11)
        ):
            session.add(
                EvaluationCase(
                    case_id=case_id,
                    dataset_version_id=DATASET_VERSION_ID,
                    external_case_id=external_id,
                    question=question,
                    expected_answer=answer,
                )
            )
        session.flush()
        finalize_dataset_version(session, DATASET_VERSION_ID)

    return True


def _build_service(session_factory):
    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
    )


class _PgLatencyDetector(Detector[ScopedDetectorInput, DetectorPolicy]):
    """A real detector that reports one latency anomaly per evaluation run."""

    def __init__(self, *, fail: bool = False) -> None:
        self.policy = DetectorPolicy(enabled=True)
        self.fail = fail

    @property
    def name(self) -> str:
        return "pg_latency"

    def detect(self, input_data: ScopedDetectorInput) -> list[Signal]:
        if self.fail:
            raise RuntimeError("pg detector exploded")

        return [
            Signal(
                signal_id=f"pg-sig-{input_data.evaluation_run_id}",
                agent_id=input_data.agent_id,
                signal_type=SignalType.LATENCY_ANOMALY,
                scope=SignalScope.EVALUATION,
                evaluation_run_id=input_data.evaluation_run_id,
                detected_at=datetime.now(timezone.utc),
                payload=LatencyAnomalyPayload(
                    metric="latency_ms",
                    observed_value=900.0,
                    expected_value=300.0,
                    deviation=600.0,
                    threshold=100.0,
                    baseline_window="p95",
                ),
            )
        ]


def _pg_detector_input(context) -> BaseModel | None:
    if not context.evaluation_run_ids:
        return None
    return ScopedDetectorInput(
        agent_id=context.agent_id,
        evaluation_run_id=context.evaluation_run_ids[0],
    )


def _build_orchestrator(session_factory, plan, detector: _PgLatencyDetector):
    binding = DetectorBinding(
        name=detector.name, detector=detector, input_factory=_pg_detector_input
    )

    return SignalDrivenOrchestrator(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
        requirements=OrchestrationRequirements.for_plan(
            plan, detector_names=(detector.name,)
        ),
        detectors=(binding,),
    )


def test_phase5_constraints_and_pin_column_exist_on_postgresql(pg_engine):
    """Migration 0007 and the models must agree on the Phase 5 schema."""
    with pg_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT indexname, indexdef FROM pg_indexes "
                "WHERE indexname IN (:a, :b, :c)"
            ),
            {
                "a": "uq_plan_executions_running",
                "b": "uq_active_deployment_per_authorization",
                "c": "uq_active_deployment_per_environment",
            },
        ).fetchall()

    assert len(rows) == 3
    for _indexname, definition in rows:
        assert "WHERE" in definition, definition

    columns = {
        column["name"]
        for column in inspect(pg_engine).get_columns(
            "expected_evaluation_matrices"
        )
    }
    assert "policy_content_hash" in columns

    check_constraints = {
        constraint["name"]
        for constraint in inspect(pg_engine).get_check_constraints(
            "deployment_steps"
        )
    }
    assert "ck_deployment_step_status" in check_constraints


def test_running_execution_uniqueness_is_enforced_by_postgresql(
    pg_session_factory, pg_seeded
):
    plan = build_plan()
    _build_service(pg_session_factory).persist_plan(plan)

    with pytest.raises(IntegrityError):
        with pg_session_factory() as session:
            for execution_id in ("pg-exec-a", "pg-exec-b"):
                session.add(
                    PersistedPlanExecution(
                        execution_id=execution_id,
                        plan_id=plan.plan_id,
                        status="running",
                        evaluation_run_ids=[],
                    )
                )
            session.flush()


def test_release_and_deployment_path_runs_on_postgresql(
    pg_session_factory, pg_seeded
):
    service = _build_service(pg_session_factory)
    result = service.run(build_plan(), idempotency_key="pg-run-1")

    assert result.outcome == "allowed"

    # The policy pin was persisted before execution and reused at decision time.
    with pg_session_factory() as session:
        matrix = session.execute(
            text(
                "SELECT policy_version, policy_content_hash FROM "
                "expected_evaluation_matrices WHERE execution_id = :execution_id"
            ),
            {"execution_id": result.execution_id},
        ).fetchone()

    assert matrix[0] == DEFAULT_RULES.policy_version
    assert matrix[1]

    target = RecordingDeploymentTarget()
    executor = DeploymentExecutor(
        session_factory=pg_session_factory,
        target=target,
        health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
    )
    authorization = executor.authorize(
        decision_id=result.decision_id,
        environment_name="staging",
    )
    deployment = executor.deploy(authorization.authorization_id)

    assert deployment.status == "deployed"

    with pg_session_factory() as session:
        latest = DeploymentRepository(session).find_latest_for_authorization(
            authorization.authorization_id
        )
        assert latest.status == "deployed"
        assert latest.deployment_id == deployment.deployment_id


def test_resume_reopens_a_failed_execution_on_postgresql(
    pg_session_factory, pg_seeded
):
    """The crash-recovery transition (failed -> running) works on real PostgreSQL.

    ``uq_plan_executions_running`` is a partial unique index, so reopening an
    execution is a state change PostgreSQL itself arbitrates rather than a
    bookkeeping flag this code could set freely.
    """
    plan = build_plan()
    detector = _PgLatencyDetector(fail=True)
    orchestrator = _build_orchestrator(pg_session_factory, plan, detector)
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="pg-resume-1")

    detector_component = detector_component_id(detector.name)
    assert orchestrator.component_states(execution.execution_id)[
        detector_component
    ] == "failed"

    with pytest.raises(CompletionBarrierError):
        service.assert_completion_barrier(execution.execution_id)

    # The transient detector failure is gone.
    detector.fail = False

    result = orchestrator.resume(execution.execution_id)

    assert result.release.decision_id
    assert orchestrator.component_states(execution.execution_id)[
        detector_component
    ] == "succeeded"

    with pg_session_factory() as session:
        row = session.get(PersistedPlanExecution, execution.execution_id)
        assert row is not None
        assert row.status == "completed"
        assert row.error_type is None

    # One signal per evaluation run: the retry persisted it once, not twice.
    with pg_session_factory() as session:
        signal_count = session.execute(
            text(
                "SELECT count(*) FROM persisted_signals WHERE detector_name = "
                ":name"
            ),
            {"name": detector.name},
        ).scalar_one()

    assert signal_count == 1


def test_resume_reopens_a_completed_execution_whose_barrier_failed(
    pg_session_factory, pg_seeded
):
    """A completed execution that never satisfied its matrix may still resume."""
    plan = build_plan()
    detector = _PgLatencyDetector(fail=False)
    orchestrator = _build_orchestrator(pg_session_factory, plan, detector)
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="pg-resume-2")

    # Force the barrier to fail by downgrading a required signal-backed state.
    with pg_session_factory() as session:
        session.execute(
            text(
                "UPDATE evaluation_component_states SET status = 'failed' "
                "WHERE component_id = :component"
            ),
            {"component": detector_component_id(detector.name)},
        )

    with pytest.raises(CompletionBarrierError):
        service.assert_completion_barrier(execution.execution_id)

    result = orchestrator.resume(execution.execution_id)

    assert result.release.decision_id
    assert orchestrator.component_states(execution.execution_id)[
        detector_component_id(detector.name)
    ] == "succeeded"


def test_execution_leases_exist_on_postgresql(pg_engine):
    """Migration 0009 and the model must agree on the lease schema."""
    columns = {
        column["name"]: column
        for column in inspect(pg_engine).get_columns("plan_executions")
    }

    assert {"lease_owner", "lease_expires_at"} <= set(columns)
    # Nullable on purpose: a row written before leasing existed cannot claim an
    # owner, and a terminal row must be able to hold none.
    assert columns["lease_owner"]["nullable"] is True
    assert columns["lease_expires_at"]["nullable"] is True

    with pg_engine.connect() as connection:
        definition = connection.execute(
            text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = :name"
            ),
            {"name": "ix_plan_executions_expired_lease"},
        ).scalar_one()

    # Partial: the reconciler's scan stays proportional to live attempts.
    assert "WHERE" in definition
    assert "running" in definition


def test_resume_refuses_a_live_lease_on_postgresql(pg_session_factory, pg_seeded):
    """A live claim is not stolen, even though the row looks resumable."""
    plan = build_plan()
    detector = _PgLatencyDetector()
    orchestrator = _build_orchestrator(pg_session_factory, plan, detector)
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="pg-lease-live")

    # A worker is (or appears to be) still inside the attempt.
    with pg_session_factory() as session:
        session.execute(
            text(
                "UPDATE plan_executions SET status = 'running', "
                "lease_owner = 'live-worker', "
                "lease_expires_at = now() + interval '10 minutes' "
                "WHERE execution_id = :id"
            ),
            {"id": execution.execution_id},
        )

    with pytest.raises(ReleaseExecutionError, match="live attempt is not taken"):
        orchestrator.resume(execution.execution_id)

    with pg_session_factory() as session:
        row = session.get(PersistedPlanExecution, execution.execution_id)
        assert row is not None
        assert row.status == "running"
        assert row.lease_owner == "live-worker"

    # The sweep does not even consider it, so "reconcile everything" cannot
    # race a worker that is still writing.
    assert orchestrator.reconcile(limit=10).scanned == 0


def test_resume_reclaims_an_expired_lease_on_postgresql(
    pg_session_factory, pg_seeded
):
    """The dead worker's attempt is continued, not duplicated.

    Reclaiming is a state change on the same row, so
    ``uq_plan_executions_running`` keeps arbitrating concurrency: no second
    running execution is created for the plan.
    """
    plan = build_plan()
    detector = _PgLatencyDetector()
    orchestrator = _build_orchestrator(pg_session_factory, plan, detector)
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="pg-lease-dead")

    with pg_session_factory() as session:
        session.execute(
            text(
                "UPDATE plan_executions SET status = 'running', "
                "lease_owner = 'dead-worker', "
                "lease_expires_at = now() - interval '1 minute' "
                "WHERE execution_id = :id"
            ),
            {"id": execution.execution_id},
        )

    report = orchestrator.reconcile(limit=10)

    assert report.scanned == 1
    assert [item.execution_id for item in report.resumed] == [
        execution.execution_id
    ]
    assert report.resumed[0].decision_id

    with pg_session_factory() as session:
        row = session.get(PersistedPlanExecution, execution.execution_id)
        assert row is not None
        assert row.status == "completed"
        assert row.lease_owner is None
        assert row.lease_expires_at is None

        remaining = session.execute(
            text(
                "SELECT count(*) FROM plan_executions "
                "WHERE plan_id = :plan_id"
            ),
            {"plan_id": plan.plan_id},
        ).scalar_one()

    assert remaining == 1

    # Nothing left for the next sweep.
    assert orchestrator.reconcile(limit=10).scanned == 0


def test_reconcile_resumes_a_failed_execution_on_postgresql(
    pg_session_factory, pg_seeded
):
    """A ``failed`` row is exactly what the sweep exists for."""
    plan = build_plan()
    detector = _PgLatencyDetector()
    orchestrator = _build_orchestrator(pg_session_factory, plan, detector)
    service = orchestrator.service
    service.persist_plan(plan)
    execution = service.execute_plan(plan.plan_id, idempotency_key="pg-sweep-failed")

    # What a killed worker leaves behind.
    with pg_session_factory() as session:
        session.execute(
            text(
                "UPDATE plan_executions SET status = 'failed', "
                "completed_at = now(), error_type = 'RuntimeError', "
                "error_message = 'worker killed', lease_owner = NULL, "
                "lease_expires_at = NULL WHERE execution_id = :id"
            ),
            {"id": execution.execution_id},
        )

    report = orchestrator.reconcile(limit=10)

    assert report.scanned == 1
    assert report.resumed[0].decision_id
    assert report.complete is True

    with pg_session_factory() as session:
        row = session.get(PersistedPlanExecution, execution.execution_id)
        assert row is not None
        assert row.status == "completed"
        assert row.error_type is None


def test_repeatable_migrations_apply_more_than_once(pg_engine):
    """0005-0010 are designed to be re-applied on a schema they already built."""
    migrations = (
        "0005_release_decision_slice.sql",
        "0006_completion_barrier_and_deployment.sql",
        "0007_phase5_reliability.sql",
        "0008_orchestration_component_state.sql",
        "0009_execution_lease.sql",
        "0010_agent_version_artifacts.sql",
    )

    for _attempt in range(2):
        for name in migrations:
            path = os.path.join(DEFAULT_MIGRATIONS_DIR, name)
            with open(path, encoding="utf-8") as handle:
                script = handle.read()

            with pg_engine.begin() as connection:
                for statement in split_sql(script):
                    connection.exec_driver_sql(statement)


class _FixedMetric:
    """An evaluator that always reports the same status for its metric."""

    def __init__(self, metric_name: str, status) -> None:
        self.metric_name = metric_name
        self._status = status

    def evaluate(self, target):
        from ai_eval_platform.evaluation.domain import EvaluationMeasurement

        return EvaluationMeasurement(
            metric_name=self.metric_name,
            status=self._status,
            score=1.0 if self._status.value == "success" else None,
            feedback=f"fixed {self._status.value}",
        )


def _metric_service(session_factory, *, retrieval_status=None):
    from ai_eval_platform.evaluation.domain import EvaluationStatus
    from ai_eval_platform.evaluation.plan_executor import default_evaluators

    evaluators = [
        evaluator
        for evaluator in default_evaluators()
        if evaluator.metric_name != "retrieval"
    ]
    evaluators.append(
        _FixedMetric(
            "groundedness",
            EvaluationStatus.SUCCESS,
        )
    )
    evaluators.append(
        _FixedMetric(
            "retrieval",
            retrieval_status or EvaluationStatus.SUCCESS,
        )
    )

    return ReleaseEvaluationService(
        session_factory=session_factory,
        executor=FixtureAgentExecutor(
            answers=correct_answers(),
            evaluators=tuple(evaluators),
        ),
    )


def test_metric_statuses_round_trip_through_postgresql(
    pg_session_factory, pg_seeded
):
    """The barrier reads each row's status out of a real JSON column.

    On SQLite the payload is decoded by the same codec that wrote it; on
    PostgreSQL it crosses an actual ``json`` column, so this is the only place
    that proves the ``success``/``unavailable``/``error`` distinction the
    ``unmeasured`` reason depends on survives the round trip.
    """
    from ai_eval_platform.evaluation.domain import EvaluationStatus

    service = _metric_service(pg_session_factory)
    result = service.run(build_plan(), idempotency_key="pg-metrics-ok")

    report = service.completion_barrier_report(result.execution_id)
    assert report.satisfied is True, report.unmet_requirements

    with pg_session_factory() as session:
        rows = session.execute(
            text(
                "SELECT metric_name, metrics->>'status' AS status "
                "FROM evaluation_results WHERE metric_name = ANY(:names)"
            ),
            {"names": ["retrieval", "groundedness"]},
        ).fetchall()

    assert rows
    assert {row[1] for row in rows} == {EvaluationStatus.SUCCESS.value}

    # The same verdict is re-derived from a completely new connection.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    other_engine = create_engine(DATABASE_URL, future=True)

    @contextmanager
    def fresh_factory():
        session = Session(other_engine, expire_on_commit=False)
        try:
            yield session
            session.commit()
        finally:
            session.close()

    try:
        rebuilt = service.__class__(
            session_factory=fresh_factory,
            executor=FixtureAgentExecutor(answers=correct_answers()),
        )
        assert (
            rebuilt.completion_barrier_report(result.execution_id)
            .unmet_requirements
            == report.unmet_requirements
        )
    finally:
        other_engine.dispose()


def test_an_unreadable_status_in_postgresql_is_unmeasured_not_missing(
    pg_session_factory, pg_seeded
):
    """A row can exist and still prove nothing — including a malformed payload.

    ``json`` accepts an array where the reader expects an object, which is
    exactly the shape that used to raise instead of failing closed.
    """
    service = _metric_service(pg_session_factory)
    result = service.run(build_plan(), idempotency_key="pg-metrics-bad")

    assert service.completion_barrier_report(result.execution_id).satisfied

    for payload in ('{"status": "unavailable"}', '["status", "success"]'):
        with pg_session_factory() as session:
            session.execute(
                text(
                    "UPDATE evaluation_results SET metrics = CAST(:payload AS json) "
                    "WHERE metric_name = 'retrieval'"
                ),
                {"payload": payload},
            )

        report = service.completion_barrier_report(result.execution_id)
        component = (
            f"evaluation:{CANDIDATE_VERSION}:{DATASET_VERSION_ID}"
        )

        assert report.satisfied is False
        assert f"{component}.unmeasured:retrieval" in report.unmet_requirements
        # Produced, therefore not missing.
        assert f"{component}.metric:retrieval" not in report.unmet_requirements
