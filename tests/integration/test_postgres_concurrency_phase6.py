"""Phase 6 — Phase 5 guarantees under real PostgreSQL concurrency.

Every worker here gets its own :class:`SessionFactory` (own engine, own pool),
so two workers hold two distinct physical PostgreSQL connections. Tests assert
distinct ``pg_backend_pid()`` values and coordinate with barriers/events, not
sleeps, and always re-read the persisted state through a fresh session.

Scenarios covered:

1. two concurrent executions of one plan;
2. two concurrent deployments into one environment;
3. two concurrent deployments of one authorization;
4. two concurrent authorization requests for one (decision, environment);
5. concurrent identical component results;
6. concurrent conflicting component results;
7. promotion racing rollback;
8. unique-constraint recovery (rollback and savepoint);
9. interrupted external apply (crash ambiguity) and restoration transitions.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.deployment import (
    DeploymentAmbiguityError,
    DeploymentExecutionError,
    DeploymentExecutor,
    HealthCheckResult,
    HealthStatus,
    RecordingDeploymentTarget,
    StaticHealthProbe,
    rollback_deployment,
)
from ai_eval_platform.deployment.registry import ArtifactRegistry, EnvironmentRegistry
from ai_eval_platform.release import (
    ComponentKind,
    ExpectedComponent,
    ReleaseEvaluationService,
)
from ai_eval_platform.release.fixture import FixtureAgentExecutor
from ai_eval_platform.storage.models import (
    Deployment,
    DeploymentAuthorization,
    DeploymentEnvironment,
    DeploymentStep,
    EvaluationComponentState,
    PersistedEvaluationMatrix,
    PersistedPlanExecution,
)
from ai_eval_platform.storage.repositories import (
    DeploymentAuthorizationRepository,
    DeploymentEnvironmentRepository,
    DeploymentRepository,
    DeploymentStepRepository,
)

from tests.integration.postgres_support import (
    SessionFactory,
    apply_migrations,
    fresh_database,
    requires_postgres,
    seed_release_data,
)
from tests.release.conftest import (
    CANDIDATE_VERSION,
    build_plan,
)
from tests.release.test_release_slice import correct_answers

pytestmark = requires_postgres

CI_COMPONENT = ExpectedComponent(
    component_id="ci_cd:build",
    kind=ComponentKind.CI_CD,
    required=True,
    description="The CI build that gates the candidate must succeed.",
)

BARRIER_TIMEOUT = 20


class ReleaseDatabase:
    """A migrated, seeded database that hands out independent session factories."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._factories: list[SessionFactory] = []

    def factory(self) -> SessionFactory:
        factory = SessionFactory(self.url)
        self._factories.append(factory)
        return factory

    def dispose(self) -> None:
        for factory in self._factories:
            factory.dispose()


@pytest.fixture()
def release_db():
    with fresh_database("ai_eval_conc") as url:
        apply_migrations(url)
        database = ReleaseDatabase(url)
        seed_release_data(database.factory())

        try:
            yield database
        finally:
            database.dispose()


def _service(factory, *, extra=()):
    return ReleaseEvaluationService(
        session_factory=factory,
        executor=FixtureAgentExecutor(answers=correct_answers()),
        extra_required_components=tuple(extra),
    )


def _run_threads(targets: list, *, timeout: float = 60.0) -> None:
    threads = [threading.Thread(target=target, daemon=True) for target in targets]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)

    assert not any(thread.is_alive() for thread in threads), "worker hung"


# ---------------------------------------------------------------------------
# 0. The harness itself
# ---------------------------------------------------------------------------


def test_workers_hold_independent_physical_connections(release_db):
    """Two factories must be served by two PostgreSQL backends."""
    first = release_db.factory()
    second = release_db.factory()

    assert first.backend_pid() != second.backend_pid()

    # ... and the same holds for sessions opened concurrently.
    pids: list[int] = []

    def worker(factory):
        with factory() as session:
            pids.append(
                int(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
            )

    _run_threads(
        [
            lambda: worker(release_db.factory()),
            lambda: worker(release_db.factory()),
        ]
    )

    assert len(set(pids)) == 2


# ---------------------------------------------------------------------------
# 1. Two concurrent executions of one plan
# ---------------------------------------------------------------------------


def test_concurrent_executions_keep_at_most_one_running(release_db, monkeypatch):
    """`uq_plan_executions_running` must decide the race, not a check-then-act."""
    plan = build_plan()
    _service(release_db.factory()).persist_plan(plan)

    # Pre-pin the ruleset so the race is about executions, not policy inserts.
    with release_db.factory()() as session:
        from ai_eval_platform.policy.engine import DEFAULT_RULES, ensure_policy_version

        ensure_policy_version(session, DEFAULT_RULES)

    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    original_pin = ReleaseEvaluationService._pin_policy_version

    def pin_after_sync(self, plan_arg):
        pinned = original_pin(self, plan_arg)
        # Both requests have now read the plan as eligible; neither has written.
        barrier.wait()
        return pinned

    monkeypatch.setattr(
        ReleaseEvaluationService, "_pin_policy_version", pin_after_sync
    )

    outcomes: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        service = _service(release_db.factory())

        try:
            execution = service.execute_plan(
                plan.plan_id, idempotency_key=f"race-{index}"
            )
            result = ("completed", execution.execution_id)
        except Exception as exc:  # noqa: BLE001 - outcome is the assertion
            result = ("refused", f"{type(exc).__name__}: {exc}")

        with lock:
            outcomes.append(result)

    _run_threads([lambda: worker(0), lambda: worker(1)])

    kinds = sorted(kind for kind, _ in outcomes)
    assert kinds == ["completed", "refused"], outcomes

    refusal = next(message for kind, message in outcomes if kind == "refused")
    assert "already has a running execution" in refusal, refusal

    with release_db.factory()() as session:
        executions = list(session.scalars(select(PersistedPlanExecution)))
        assert len(executions) == 1, [
            (row.execution_id, row.status) for row in executions
        ]
        assert executions[0].status == "completed"

        # The refused request must not have left a matrix behind.
        assert (
            session.scalar(
                select(func.count()).select_from(PersistedEvaluationMatrix)
            )
            == 1
        )


# ---------------------------------------------------------------------------
# 2/3. Concurrent deployments
# ---------------------------------------------------------------------------


def _two_authorizations(release_db) -> tuple[str, str, str]:
    """Two allowed decisions -> two authorizations for the same environment."""
    service = _service(release_db.factory())
    first = service.run(build_plan(), idempotency_key="deploy-race-1")
    second = service.run(build_plan(), idempotency_key="deploy-race-2")

    executor = DeploymentExecutor(
        session_factory=release_db.factory(),
        target=RecordingDeploymentTarget(),
        health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
    )
    authorization_a = executor.authorize(
        decision_id=first.decision_id, environment_name="shared-env"
    )
    authorization_b = executor.authorize(
        decision_id=second.decision_id, environment_name="shared-env"
    )
    assert authorization_a.environment_id == authorization_b.environment_id

    return (
        authorization_a.authorization_id,
        authorization_b.authorization_id,
        authorization_a.environment_id,
    )


def _barrier_on_deployment_insert(monkeypatch, barrier):
    original = DeploymentRepository.create

    def create_together(self, deployment):
        barrier.wait(timeout=BARRIER_TIMEOUT)
        return original(self, deployment)

    monkeypatch.setattr(DeploymentRepository, "create", create_together)


def test_concurrent_deployments_into_one_environment_are_serialised(
    release_db, monkeypatch
):
    """`uq_active_deployment_per_environment` must refuse the second rollout."""
    first_id, second_id, environment_id = _two_authorizations(release_db)
    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    _barrier_on_deployment_insert(monkeypatch, barrier)

    outcomes: list[tuple[str, str, int]] = []
    lock = threading.Lock()

    def worker(authorization_id: str, index: int) -> None:
        factory = release_db.factory()

        def target_apply(**kwargs):
            return None

        target = RecordingDeploymentTarget()
        executor = DeploymentExecutor(
            session_factory=factory,
            target=target,
            health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
        )

        try:
            deployment = executor.deploy(authorization_id)
            result = ("deployed", deployment.deployment_id, index)
        except Exception as exc:  # noqa: BLE001
            result = (f"{type(exc).__name__}: {exc}", "", index)

        with lock:
            outcomes.append(result)

    _run_threads(
        [
            lambda: worker(first_id, 1),
            lambda: worker(second_id, 2),
        ]
    )

    deployed = [row for row in outcomes if row[0] == "deployed"]
    refused = [row for row in outcomes if row[0] != "deployed"]
    assert len(deployed) == 1, outcomes
    assert len(refused) == 1, outcomes
    assert "concurrent rollout is already active" in refused[0][0], refused

    with release_db.factory()() as session:
        environment = DeploymentEnvironmentRepository(session).get_required(
            environment_id
        )
        assert environment.current_artifact_id is not None

        rows = DeploymentRepository(session).list_for_environment(environment_id)
        assert len(rows) == 1
        assert rows[0].status == "deployed"

        active = session.scalar(
            select(func.count())
            .select_from(Deployment)
            .where(Deployment.status.in_(("pending", "in_progress")))
        )
        assert active == 0


def test_concurrent_deployments_of_one_authorization_are_serialised(
    release_db, monkeypatch
):
    """`uq_active_deployment_per_authorization` refuses the duplicate."""
    service = _service(release_db.factory())
    decision = service.run(build_plan(), idempotency_key="deploy-same-auth")

    executor = DeploymentExecutor(
        session_factory=release_db.factory(),
        target=RecordingDeploymentTarget(),
        health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
    )
    authorization = executor.authorize(
        decision_id=decision.decision_id, environment_name="auth-env"
    )

    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    _barrier_on_deployment_insert(monkeypatch, barrier)

    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        executor = DeploymentExecutor(
            session_factory=release_db.factory(),
            target=RecordingDeploymentTarget(),
            health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
        )

        try:
            deployment = executor.deploy(authorization.authorization_id)
            outcome = f"deployed:{deployment.deployment_id}"
        except Exception as exc:  # noqa: BLE001
            outcome = f"refused:{type(exc).__name__}: {exc}"

        with lock:
            outcomes.append(outcome)

    _run_threads([worker, worker])

    assert len([o for o in outcomes if o.startswith("deployed:")]) == 1, outcomes
    refused = [o for o in outcomes if o.startswith("refused:")]
    assert len(refused) == 1
    assert "concurrent rollout is already active" in refused[0]

    with release_db.factory()() as session:
        rows = list(session.scalars(select(Deployment)))
        assert len(rows) == 1
        assert rows[0].status == "deployed"


# ---------------------------------------------------------------------------
# 4. Concurrent authorization creation
# ---------------------------------------------------------------------------


def test_concurrent_authorization_requests_converge_on_one_row(
    release_db, monkeypatch
):
    """The unique (decision, environment) constraint resolves the race."""
    service = _service(release_db.factory())
    decision = service.run(build_plan(), idempotency_key="auth-race")

    # Warm the environment/artifact registries so the race is the authorization
    # insert itself.
    with release_db.factory()() as session:
        EnvironmentRegistry(session).get_or_create("auth-race-env")
        ArtifactRegistry(session).register(CANDIDATE_VERSION)

    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    original_create = DeploymentAuthorizationRepository.create

    def create_together(self, authorization):
        barrier.wait(timeout=BARRIER_TIMEOUT)
        return original_create(self, authorization)

    monkeypatch.setattr(
        DeploymentAuthorizationRepository, "create", create_together
    )

    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        executor = DeploymentExecutor(
            session_factory=release_db.factory(),
            target=RecordingDeploymentTarget(),
            health_probe=StaticHealthProbe(),
        )

        try:
            authorization = executor.authorize(
                decision_id=decision.decision_id,
                environment_name="auth-race-env",
            )
            outcome = f"ok:{authorization.authorization_id}"
        except Exception as exc:  # noqa: BLE001
            outcome = f"error:{type(exc).__name__}: {exc}"

        with lock:
            outcomes.append(outcome)

    _run_threads([worker, worker])

    # Either both requests converged on the same row, or the loser was refused
    # explicitly; silently creating two rows would be the defect.
    with release_db.factory()() as session:
        rows = list(session.scalars(select(DeploymentAuthorization)))
        assert len(rows) == 1, outcomes
        persisted_id = rows[0].authorization_id

    assert all(o.startswith(("ok:", "error:")) for o in outcomes), outcomes
    for outcome in outcomes:
        if outcome.startswith("ok:"):
            assert outcome.split(":", 1)[1] == persisted_id

    # A later (sequential) request must find the same authorization.
    converged = DeploymentExecutor(
        session_factory=release_db.factory(),
        target=RecordingDeploymentTarget(),
        health_probe=StaticHealthProbe(),
    ).authorize(
        decision_id=decision.decision_id, environment_name="auth-race-env"
    )
    assert converged.authorization_id == persisted_id


# ---------------------------------------------------------------------------
# 5/6. Concurrent component results
# ---------------------------------------------------------------------------


def _execution_with_ci_component(release_db, key: str):
    service = _service(release_db.factory(), extra=(CI_COMPONENT,))
    plan = build_plan()
    service.persist_plan(plan)
    return service.execute_plan(plan.plan_id, idempotency_key=key)


def test_concurrent_identical_component_results_are_recorded_once(release_db):
    execution = _execution_with_ci_component(release_db, "component-identical")

    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        service = _service(release_db.factory(), extra=(CI_COMPONENT,))
        barrier.wait(timeout=BARRIER_TIMEOUT)

        try:
            service.record_component_result(
                execution_id=execution.execution_id,
                component_id="ci_cd:build",
                status="succeeded",
                result_ref="ci-build-1",
            )
            outcome = "ok"
        except Exception as exc:  # noqa: BLE001
            outcome = f"{type(exc).__name__}: {exc}"

        with lock:
            outcomes.append(outcome)

    _run_threads([worker, worker])

    assert outcomes == ["ok", "ok"], outcomes

    with release_db.factory()() as session:
        rows = list(
            session.scalars(
                select(EvaluationComponentState).where(
                    EvaluationComponentState.component_id == "ci_cd:build"
                )
            )
        )

    assert len(rows) == 1
    assert rows[0].status == "succeeded"
    assert rows[0].result_ref == "ci-build-1"


def _synchronise_before_execution_lock(monkeypatch, barrier):
    """Make both workers reach the execution row lock before either takes it.

    Without this the test would pass because one request simply finishes before
    the other starts, which proves nothing about concurrent conflict handling.
    """
    from ai_eval_platform.storage.repositories import (
        PersistedPlanExecutionRepository,
    )

    original_get_for_update = PersistedPlanExecutionRepository.get_for_update
    local = threading.local()

    def synchronised_get_for_update(self, execution_id, *args, **kwargs):
        if not getattr(local, "waited", False):
            local.waited = True
            barrier.wait(timeout=BARRIER_TIMEOUT)
        return original_get_for_update(self, execution_id, *args, **kwargs)

    monkeypatch.setattr(
        PersistedPlanExecutionRepository,
        "get_for_update",
        synchronised_get_for_update,
    )


def test_concurrent_conflicting_component_results_are_refused(
    release_db, monkeypatch
):
    """Two different outcomes for one component: one wins, one is refused."""
    execution = _execution_with_ci_component(release_db, "component-conflict")

    barrier = threading.Barrier(2, timeout=BARRIER_TIMEOUT)
    _synchronise_before_execution_lock(monkeypatch, barrier)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(result_ref: str) -> None:
        service = _service(release_db.factory(), extra=(CI_COMPONENT,))
        barrier.wait(timeout=BARRIER_TIMEOUT)

        try:
            service.record_component_result(
                execution_id=execution.execution_id,
                component_id="ci_cd:build",
                status="succeeded",
                result_ref=result_ref,
            )
            outcome = f"ok:{result_ref}"
        except Exception as exc:  # noqa: BLE001
            outcome = f"refused:{result_ref}:{type(exc).__name__}: {exc}"

        with lock:
            outcomes.append(outcome)

    _run_threads(
        [
            lambda: worker("ci-build-a"),
            lambda: worker("ci-build-b"),
        ]
    )

    accepted = [o for o in outcomes if o.startswith("ok:")]
    refused = [o for o in outcomes if o.startswith("refused:")]

    assert len(accepted) == 1, outcomes
    assert len(refused) == 1, outcomes
    assert "conflicting duplicate" in refused[0], refused

    with release_db.factory()() as session:
        rows = list(
            session.scalars(
                select(EvaluationComponentState).where(
                    EvaluationComponentState.component_id == "ci_cd:build"
                )
            )
        )

    assert len(rows) == 1
    assert rows[0].result_ref == accepted[0].split(":", 1)[1]


# ---------------------------------------------------------------------------
# 7. Promotion racing rollback
# ---------------------------------------------------------------------------


def test_promotion_racing_rollback_cannot_both_win(release_db):
    """A rollback committed from another connection must defeat promotion."""
    service = _service(release_db.factory())
    decision = service.run(build_plan(), idempotency_key="promote-race")

    target = RecordingDeploymentTarget()
    rollback_factory = release_db.factory()
    deployment_id_holder: dict[str, str] = {}

    class ConcurrentRollbackProbe:
        """Runs a real rollback on another connection at the health boundary."""

        def __init__(self) -> None:
            self.done = False

        def check(self, *, environment_id, artifact_id, percentage):
            if not self.done:
                self.done = True
                with rollback_factory() as session:
                    latest = DeploymentRepository(
                        session
                    ).find_latest_for_authorization(
                        deployment_id_holder["authorization_id"]
                    )
                    deployment_id_holder["deployment_id"] = latest.deployment_id

                rollback = rollback_deployment(
                    rollback_factory,
                    target,
                    deployment_id=deployment_id_holder["deployment_id"],
                    reason="operator rollback from a second connection",
                )
                assert rollback.status == "rolled_back"

            return HealthCheckResult(
                status=HealthStatus.HEALTHY, detail="healthy"
            )

    executor = DeploymentExecutor(
        session_factory=release_db.factory(),
        target=target,
        health_probe=ConcurrentRollbackProbe(),
    )
    authorization = executor.authorize(
        decision_id=decision.decision_id, environment_name="promote-race-env"
    )
    deployment_id_holder["authorization_id"] = authorization.authorization_id

    with pytest.raises(DeploymentExecutionError, match="NOT promoted"):
        executor.deploy(authorization.authorization_id)

    with release_db.factory()() as session:
        deployment = DeploymentRepository(session).get_required(
            deployment_id_holder["deployment_id"]
        )
        environment = DeploymentEnvironmentRepository(session).get_required(
            authorization.environment_id
        )
        assert deployment.status == "rolled_back"
        # The rollback restored the (empty) previous artefact; promotion did not
        # move the environment to the candidate.
        assert environment.current_artifact_id != authorization.artifact_id

    assert target.restored, "the concurrent rollback must have restored"
    assert authorization.artifact_id not in [
        call["artifact_id"] for call in target.restored
    ]


# ---------------------------------------------------------------------------
# 8. Unique-constraint recovery
# ---------------------------------------------------------------------------


def test_unique_violation_rolls_back_without_partial_state(release_db):
    plan = build_plan()
    _service(release_db.factory()).persist_plan(plan)

    factory = release_db.factory()

    with pytest.raises(IntegrityError):
        with factory() as session:
            for execution_id in ("tx-a", "tx-b"):
                session.add(
                    PersistedPlanExecution(
                        execution_id=execution_id,
                        plan_id=plan.plan_id,
                        status="running",
                        evaluation_run_ids=[],
                    )
                )
            session.flush()

    # Nothing survived the failed transaction.
    with factory() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(PersistedPlanExecution)
            )
            == 0
        )
        assert session.scalar(
            select(PersistedPlanExecution.status).where(
                PersistedPlanExecution.plan_id == plan.plan_id
            )
        ) is None

    # The same connection is usable again after the rollback.
    with factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id="tx-after-recovery",
                plan_id=plan.plan_id,
                status="completed",
                evaluation_run_ids=[],
            )
        )
    with factory() as session:
        assert session.get(
            PersistedPlanExecution, "tx-after-recovery"
        ) is not None


def test_savepoint_recovery_keeps_earlier_work(release_db):
    plan = build_plan()
    _service(release_db.factory()).persist_plan(plan)

    factory = release_db.factory()

    with factory() as session:
        session.add(
            PersistedPlanExecution(
                execution_id="tx-savepoint-keep",
                plan_id=plan.plan_id,
                status="completed",
                evaluation_run_ids=[],
            )
        )
        session.flush()

        with pytest.raises(IntegrityError):
            with session.begin_nested():
                session.add(
                    PersistedPlanExecution(
                        execution_id="tx-savepoint-keep",
                        plan_id=plan.plan_id,
                        status="completed",
                        evaluation_run_ids=[],
                    )
                )
                session.flush()

        session.add(
            PersistedPlanExecution(
                execution_id="tx-savepoint-after",
                plan_id=plan.plan_id,
                status="completed",
                evaluation_run_ids=[],
            )
        )

    with factory() as session:
        ids = set(
            session.scalars(
                select(PersistedPlanExecution.execution_id).where(
                    PersistedPlanExecution.plan_id == plan.plan_id
                )
            )
        )
    assert ids == {"tx-savepoint-keep", "tx-savepoint-after"}


# ---------------------------------------------------------------------------
# 9. Interrupted external apply
# ---------------------------------------------------------------------------


def _make_authorization(release_db, key: str, environment: str):
    service = _service(release_db.factory())
    decision = service.run(build_plan(), idempotency_key=key)
    executor = DeploymentExecutor(
        session_factory=release_db.factory(),
        target=RecordingDeploymentTarget(),
        health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
    )
    return executor.authorize(
        decision_id=decision.decision_id, environment_name=environment
    )


def test_interrupted_apply_stays_ambiguous_until_confirmed(release_db):
    authorization = _make_authorization(release_db, "crash-apply", "crash-env")
    target = RecordingDeploymentTarget()
    executor = DeploymentExecutor(
        session_factory=release_db.factory(),
        target=target,
        health_probe=StaticHealthProbe(status=HealthStatus.HEALTHY),
    )

    with release_db.factory()() as session:
        session.add(
            Deployment(
                authorization_id=authorization.authorization_id,
                environment_id=authorization.environment_id,
                artifact_id=authorization.artifact_id,
                strategy="canary",
                status="in_progress",
            )
        )
        session.flush()
        deployment_id = session.scalars(select(Deployment)).one().deployment_id
        DeploymentStepRepository(session).create(
            DeploymentStep(
                deployment_id=deployment_id,
                sequence=1,
                percentage=50,
                status="applying",
                health_status="unknown",
                artifact_id=authorization.artifact_id,
                detail="process died between persisting intent and applying it",
            )
        )

    with pytest.raises(DeploymentAmbiguityError):
        executor.deploy(authorization.authorization_id)

    with pytest.raises(DeploymentAmbiguityError):
        rollback_deployment(
            release_db.factory(),
            target,
            deployment_id=deployment_id,
            reason="operator recovery",
        )

    with release_db.factory()() as session:
        deployment = DeploymentRepository(session).get_required(deployment_id)
        environment = DeploymentEnvironmentRepository(session).get_required(
            authorization.environment_id
        )
    assert deployment.status == "in_progress"
    assert environment.current_artifact_id is None
    assert target.restored == []

    confirmed = rollback_deployment(
        release_db.factory(),
        target,
        deployment_id=deployment_id,
        reason="operator recovery",
        confirm_ambiguous=True,
    )
    assert confirmed.status == "rolled_back"

    with release_db.factory()() as session:
        steps = DeploymentStepRepository(session).list_for_deployment(deployment_id)
        restored = [step for step in steps if step.status == "restored"]
        assert len(restored) == 1
        # The restored step records that the interrupted step was uncertain.
        assert restored[0].health_status == HealthStatus.UNHEALTHY.value
        assert "confirmed by the operator" in (restored[0].detail or "")


def test_tampered_policy_pin_is_rejected_on_postgres(release_db):
    """A matrix cannot be repointed at another ruleset and still decide."""
    from ai_eval_platform.release import MatrixValidationError

    service = _service(release_db.factory())
    result = service.run(build_plan(), idempotency_key="pin-tamper")

    with release_db.factory()() as session:
        session.execute(
            text(
                "UPDATE expected_evaluation_matrices "
                "SET policy_content_hash = :hash"
            ),
            {"hash": "0" * 64},
        )

    # The matrix content hash covers the policy pin, so rewriting the pin in
    # place is detected instead of silently changing what the decision means.
    with pytest.raises(MatrixValidationError, match="content hash mismatch"):
        service.decide(result.bundle_id)


def test_policy_hash_drift_refuses_execution_before_it_starts(release_db):
    """The persisted ruleset is re-verified before the executor is called."""
    from ai_eval_platform.release import ReleaseExecutionError

    service = _service(release_db.factory())
    service.run(build_plan(), idempotency_key="pin-baseline")

    with release_db.factory()() as session:
        session.execute(
            text("UPDATE policy_versions SET content_hash = :hash"),
            {"hash": "f" * 64},
        )

    plan = build_plan()
    service.persist_plan(plan)

    with pytest.raises(
        ReleaseExecutionError, match="could not be pinned before execution"
    ):
        service.execute_plan(plan.plan_id, idempotency_key="pin-drift")

    # Refused *before* any execution or matrix row exists.
    with release_db.factory()() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(PersistedPlanExecution)
            )
            == 1  # only the baseline run
        )


def test_step_status_vocabulary_is_enforced_by_postgresql(release_db):
    authorization = _make_authorization(release_db, "vocab", "vocab-env")

    with release_db.factory()() as session:
        session.add(
            Deployment(
                authorization_id=authorization.authorization_id,
                environment_id=authorization.environment_id,
                artifact_id=authorization.artifact_id,
                strategy="full",
                status="in_progress",
            )
        )
        session.flush()
        deployment_id = session.scalars(select(Deployment)).one().deployment_id

    with pytest.raises(IntegrityError):
        with release_db.factory()() as session:
            DeploymentStepRepository(session).create(
                DeploymentStep(
                    deployment_id=deployment_id,
                    sequence=1,
                    percentage=100,
                    status="pretending_success",
                    health_status="unknown",
                    artifact_id=authorization.artifact_id,
                )
            )

    with release_db.factory()() as session:
        assert DeploymentStepRepository(session).list_for_deployment(
            deployment_id
        ) == []
