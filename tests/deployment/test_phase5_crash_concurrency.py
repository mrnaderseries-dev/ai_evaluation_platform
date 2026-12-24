"""Phase 5 — deployment concurrency and crash consistency.

Every test states its invariant:

* concurrent authorization converges on one row;
* at most one active rollout exists per authorization and per environment;
* a promotion that loses a race with a rollback does not claim success;
* an interrupted external change is preserved as uncertainty, never reported
  as success or as a confirmed restoration;
* a failed restoration never marks a deployment rolled back;
* repeated rollbacks are idempotent.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ai_eval_platform.deployment import (
    DeploymentAmbiguityError,
    DeploymentExecutionError,
    DeploymentExecutor,
    DeploymentRolledBackError,
    HealthCheckResult,
    HealthStatus,
    RecordingDeploymentTarget,
    StaticHealthProbe,
    rollback_deployment,
)
from ai_eval_platform.storage.models import (
    Deployment,
    DeploymentAuthorization,
    DeploymentEnvironment,
    DeploymentStep,
)
from ai_eval_platform.storage.repositories import (
    DeploymentAuthorizationRepository,
    DeploymentRepository,
    DeploymentStepRepository,
)

from tests.deployment.conftest import (  # noqa: F401  (pytest fixtures)
    allowed_decision,
    blocked_decision,
    seeded,
    session_factory,
)
from tests.deployment.test_deployment_executor import (
    environment_row,
    make_executor,
)


def count(session_factory, model) -> int:
    with session_factory() as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _add_deployment(session, *, authorization_id, environment_id, artifact_id):
    deployment = Deployment(
        authorization_id=authorization_id,
        environment_id=environment_id,
        artifact_id=artifact_id,
        strategy="canary",
        status="in_progress",
    )
    session.add(deployment)
    session.flush()
    return deployment


# ---------------------------------------------------------------------------
# A. Concurrent authorization / deployment
# ---------------------------------------------------------------------------


def test_concurrent_authorization_converges_on_one_row(
    session_factory, allowed_decision, monkeypatch
):
    executor, _target = make_executor(session_factory)
    first = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="staging",
    )

    original_find = DeploymentAuthorizationRepository.find_for_decision
    lookups = {"count": 0}

    def blind_first_lookup(self, policy_decision_id, environment_id):
        if lookups["count"] == 0:
            lookups["count"] += 1
            return None
        return original_find(self, policy_decision_id, environment_id)

    monkeypatch.setattr(
        DeploymentAuthorizationRepository, "find_for_decision",
        blind_first_lookup,
    )

    second = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="staging",
    )

    assert lookups["count"] == 1
    assert second.authorization_id == first.authorization_id
    assert count(session_factory, DeploymentAuthorization) == 1


def test_second_active_deployment_row_is_refused_by_the_database(
    session_factory, allowed_decision
):
    executor, _target = make_executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="staging",
    )

    with pytest.raises(IntegrityError):
        with session_factory() as session:
            for index in range(2):
                _add_deployment(
                    session,
                    authorization_id=authorization.authorization_id,
                    environment_id=authorization.environment_id,
                    artifact_id=authorization.artifact_id,
                )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(Deployment)
                    .where(
                        Deployment.status == "in_progress"
                    )
                )
                == 1
            )


def test_second_environment_is_refused_while_one_rollout_is_active(
    session_factory, allowed_decision, blocked_decision
):
    """Two different authorizations may not roll out to the same environment."""
    executor, _target = make_executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="shared-env",
    )

    with session_factory() as session:
        other_environment = DeploymentEnvironment(name="other-env")
        session.add(other_environment)
        session.flush()
        other_authorization = DeploymentAuthorization(
            policy_decision_id=blocked_decision.decision_id,
            plan_id=blocked_decision.plan_id,
            policy_content_hash="f" * 64,
            artifact_id=authorization.artifact_id,
            environment_id=other_environment.environment_id,
        )
        session.add(other_authorization)
        session.flush()
        other_id = other_authorization.authorization_id

    with pytest.raises(IntegrityError):
        with session_factory() as session:
            _add_deployment(
                session,
                authorization_id=authorization.authorization_id,
                environment_id=authorization.environment_id,
                artifact_id=authorization.artifact_id,
            )
            _add_deployment(
                session,
                authorization_id=other_id,
                environment_id=authorization.environment_id,
                artifact_id=authorization.artifact_id,
            )


def test_second_deploy_is_refused_while_one_is_in_progress(
    session_factory, allowed_decision
):
    executor, target = make_executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="staging",
    )

    # A concurrent request already created the active rollout.
    with session_factory() as session:
        deployment = _add_deployment(
            session,
            authorization_id=authorization.authorization_id,
            environment_id=authorization.environment_id,
            artifact_id=authorization.artifact_id,
        )
        deployment_id = deployment.deployment_id

    with pytest.raises(
        DeploymentExecutionError, match="already in progress"
    ):
        executor.deploy(authorization.authorization_id)

    assert target.applied == []
    with session_factory() as session:
        assert (
            session.scalar(
                select(func.count()).select_from(Deployment)
            )
            == 1
        )
        assert (
            DeploymentRepository(session)
            .get_required(deployment_id)
            .status
            == "in_progress"
        )


# ---------------------------------------------------------------------------
# C. Promotion racing rollback
# ---------------------------------------------------------------------------


def test_promotion_is_refused_when_a_rollback_races_the_final_step(
    session_factory, allowed_decision
):
    target = RecordingDeploymentTarget()
    holder: dict[str, str] = {}

    class ConcurrentRollbackProbe:
        """Coordinates a rollback exactly at the health-check boundary."""

        def __init__(self) -> None:
            self.done = False

        def check(self, *, environment_id, artifact_id, percentage):
            if not self.done:
                self.done = True
                with session_factory() as session:
                    latest = DeploymentRepository(
                        session
                    ).find_latest_for_authorization(
                        holder["authorization_id"]
                    )
                    deployment_id = latest.deployment_id
                rollback_deployment(
                    session_factory,
                    target,
                    deployment_id=deployment_id,
                    reason="operator rollback during the rollout",
                )
            return HealthCheckResult(
                status=HealthStatus.HEALTHY, detail="healthy"
            )

    executor = DeploymentExecutor(
        session_factory=session_factory,
        target=target,
        health_probe=ConcurrentRollbackProbe(),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="race-env",
    )
    holder["authorization_id"] = authorization.authorization_id

    with pytest.raises(DeploymentExecutionError, match="NOT promoted"):
        executor.deploy(authorization.authorization_id)

    assert environment_row(
        session_factory, authorization.environment_id
    ).current_artifact_id is None

    with session_factory() as session:
        deployment = DeploymentRepository(session).find_latest_for_authorization(
            authorization.authorization_id
        )
        assert deployment.status == "rolled_back"

    assert target.restored  # the concurrent rollback really restored


# ---------------------------------------------------------------------------
# D. Failure injection around external side effects
# ---------------------------------------------------------------------------


class ExplodingTarget(RecordingDeploymentTarget):
    """Fails before the external state changes at all."""

    def apply(self, *, environment_id, artifact_id, percentage):
        raise RuntimeError("target unreachable")


class FailingRestoreTarget(RecordingDeploymentTarget):
    """Refuses to restore: no code path may claim a successful rollback."""

    def restore(self, *, environment_id, artifact_id):
        raise RuntimeError("target refused the restore")


def test_failure_before_the_first_rollout_step_rolls_back(
    session_factory, allowed_decision
):
    executor = DeploymentExecutor(
        session_factory=session_factory,
        target=ExplodingTarget(),
        health_probe=StaticHealthProbe(),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="boom",
    )

    with pytest.raises(DeploymentRolledBackError, match="unreachable"):
        executor.deploy(authorization.authorization_id)

    assert environment_row(
        session_factory, authorization.environment_id
    ).current_artifact_id is None

    with session_factory() as session:
        deployment = DeploymentRepository(session).find_latest_for_authorization(
            authorization.authorization_id
        )
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )

    assert deployment.status == "rolled_back"
    assert [(step.percentage, step.status) for step in steps] == [
        (100, "failed"),
        (0, "restored"),
    ]


def test_health_probe_failure_after_apply_is_recorded_and_rolled_back(
    session_factory, allowed_decision
):
    class RaisingProbe:
        def check(self, *, environment_id, artifact_id, percentage):
            raise RuntimeError("metrics endpoint timed out")

    target = RecordingDeploymentTarget()
    executor = DeploymentExecutor(
        session_factory=session_factory,
        target=target,
        health_probe=RaisingProbe(),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="probe-env",
    )

    with pytest.raises(DeploymentRolledBackError, match="unknown"):
        executor.deploy(authorization.authorization_id)

    assert environment_row(
        session_factory, authorization.environment_id
    ).current_artifact_id is None

    with session_factory() as session:
        deployment = DeploymentRepository(session).find_latest_for_authorization(
            authorization.authorization_id
        )
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )

    # The apply was confirmed by the target, health was not: state says so.
    assert [(step.percentage, step.status, step.health_status) for step in steps] == [
        (100, "unknown", "unknown"),
        (0, "restored", "unknown"),
    ]
    assert target.applied  # the external change did happen
    assert target.restored  # ... and was restored


def test_interrupted_apply_blocks_retry_until_confirmed(
    session_factory, allowed_decision
):
    target = RecordingDeploymentTarget()
    executor, _ = make_executor(session_factory, target=target)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="crash-env",
    )

    # State left behind by a process that died mid-apply.
    with session_factory() as session:
        deployment = _add_deployment(
            session,
            authorization_id=authorization.authorization_id,
            environment_id=authorization.environment_id,
            artifact_id=authorization.artifact_id,
        )
        deployment_id = deployment.deployment_id
        DeploymentStepRepository(session).create(
            DeploymentStep(
                deployment_id=deployment_id,
                sequence=1,
                percentage=50,
                status="applying",
                health_status="unknown",
                artifact_id=authorization.artifact_id,
                detail="interrupted while applying",
            )
        )

    with pytest.raises(DeploymentAmbiguityError):
        executor.deploy(authorization.authorization_id)

    with pytest.raises(DeploymentAmbiguityError, match="unknown"):
        rollback_deployment(
            session_factory,
            target,
            deployment_id=deployment_id,
            reason="operator recovery",
        )

    assert environment_row(
        session_factory, authorization.environment_id
    ).current_artifact_id is None

    confirmed = rollback_deployment(
        session_factory,
        target,
        deployment_id=deployment_id,
        reason="operator recovery",
        confirm_ambiguous=True,
    )

    assert confirmed.status == "rolled_back"
    with session_factory() as session:
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment_id
        )

    restored = [step for step in steps if step.status == "restored"]
    assert len(restored) == 1
    assert "confirmed by the operator" in (restored[0].detail or "")


def test_failed_restore_never_marks_the_deployment_rolled_back(
    session_factory, allowed_decision
):
    executor = DeploymentExecutor(
        session_factory=session_factory,
        target=FailingRestoreTarget(),
        health_probe=StaticHealthProbe(),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="restore-env",
    )
    deployment = executor.deploy(authorization.authorization_id)

    with pytest.raises(RuntimeError, match="refused the restore"):
        rollback_deployment(
            session_factory,
            executor._target,
            deployment_id=deployment.deployment_id,
            reason="incident rollback",
        )

    with session_factory() as session:
        unchanged = DeploymentRepository(session).get_required(
            deployment.deployment_id
        )
        environment = session.get(
            DeploymentEnvironment, authorization.environment_id
        )

    assert unchanged.status == "deployed"
    assert unchanged.completed_at is not None
    assert environment.current_artifact_id == authorization.artifact_id

    with session_factory() as session:
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )
    assert all(step.status != "restored" for step in steps)


def test_repeated_rollback_is_idempotent(session_factory, allowed_decision):
    target = RecordingDeploymentTarget()
    executor, _ = make_executor(session_factory, target=target)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="repeat-env",
    )
    deployment = executor.deploy(authorization.authorization_id)

    first = rollback_deployment(
        session_factory,
        target,
        deployment_id=deployment.deployment_id,
        reason="first request",
    )
    second = rollback_deployment(
        session_factory,
        target,
        deployment_id=deployment.deployment_id,
        reason="duplicate request",
    )

    assert first.deployment_id == second.deployment_id
    assert first.status == second.status == "rolled_back"
    assert first.failure_reason == "first request"
    assert len(target.restored) == 1

    with session_factory() as session:
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )
    assert len([step for step in steps if step.status == "restored"]) == 1


# ---------------------------------------------------------------------------
# Authorization scope
# ---------------------------------------------------------------------------


def test_authorizations_are_bound_to_their_own_environment(
    session_factory, allowed_decision
):
    executor, target = make_executor(session_factory)
    first = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="env-a",
    )
    second = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="env-b",
    )

    assert first.authorization_id != second.authorization_id
    assert first.environment_id != second.environment_id

    deployment = executor.deploy(first.authorization_id)
    assert deployment.environment_id == first.environment_id

    # Only the authorized environment moved; the sibling stayed untouched.
    assert environment_row(
        session_factory, first.environment_id
    ).current_artifact_id == first.artifact_id
    assert environment_row(
        session_factory, second.environment_id
    ).current_artifact_id is None

    assert {
        call["environment_id"] for call in target.applied
    } == {first.environment_id}
