"""Phase 4 — deployment execution, rollout health and rollback.

Every assertion is on persisted state or on the recorded target calls: an
``allowed`` decision authorizes, blocked/review do not, an unhealthy rollout
restores the previous artefact, and the environment row always states which
artefact is actually serving.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.deployment import (
    ArtifactRegistry,
    DeploymentAuthorizationError,
    DeploymentExecutionError,
    DeploymentExecutor,
    DeploymentRolledBackError,
    EnvironmentRegistry,
    HealthStatus,
    RecordingDeploymentTarget,
    SequenceHealthProbe,
    StaticHealthProbe,
    rollback_deployment,
)
from ai_eval_platform.storage.models import (
    DeploymentArtifact,
    DeploymentEnvironment,
    PersistedEvidenceBundle,
    PolicyDecision,
)
from ai_eval_platform.storage.repositories import (
    DeploymentRepository,
    DeploymentStepRepository,
    EntityNotFoundError,
)

from tests.deployment.conftest import (  # noqa: F401  (pytest fixtures)
    allowed_decision,
    blocked_decision,
    review_decision,
    seeded,
    session_factory,
)
from tests.release.conftest import BASELINE_VERSION, CANDIDATE_VERSION


def make_executor(session_factory, probe=None, target=None):
    target = target or RecordingDeploymentTarget()
    executor = DeploymentExecutor(
        session_factory=session_factory,
        target=target,
        health_probe=probe or StaticHealthProbe(),
    )
    return executor, target


def environment_row(session_factory, environment_id):
    with session_factory() as session:
        return session.get(DeploymentEnvironment, environment_id)


def test_allowed_decision_deploys_the_candidate_artifact(
    session_factory, allowed_decision
):
    executor, target = make_executor(session_factory)

    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="staging",
    )
    deployment = executor.deploy(authorization.authorization_id)

    assert deployment.status == "deployed"
    assert deployment.artifact_id == authorization.artifact_id

    # The target really received the rollout call at 100%.
    assert target.applied == [
        {
            "environment_id": authorization.environment_id,
            "artifact_id": authorization.artifact_id,
            "percentage": 100,
        }
    ]

    with session_factory() as session:
        environment = session.get(
            DeploymentEnvironment, authorization.environment_id
        )
        artifact = session.get(
            DeploymentArtifact, environment.current_artifact_id
        )
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )

    assert artifact.agent_version_id == CANDIDATE_VERSION
    assert [(step.percentage, step.status) for step in steps] == [
        (100, "healthy")
    ]


@pytest.mark.parametrize("fixture_name", ["blocked_decision", "review_decision"])
def test_non_allowed_decision_never_authorizes(
    request, session_factory, fixture_name
):
    decision = request.getfixturevalue(fixture_name)
    executor, _target = make_executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match="only an 'allowed'"):
        executor.authorize(
            decision_id=decision.decision_id,
            environment_name="production",
        )


def test_missing_authorization_is_refused(session_factory):
    executor, target = make_executor(session_factory)

    with pytest.raises(EntityNotFoundError):
        executor.deploy("does-not-exist")

    assert target.applied == []


def test_canary_rollout_applies_each_step_and_promotes(
    session_factory, allowed_decision
):
    executor, target = make_executor(
        session_factory,
        probe=SequenceHealthProbe(
            [
                HealthStatus.HEALTHY,
                HealthStatus.HEALTHY,
                HealthStatus.HEALTHY,
            ]
        ),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="canary-env",
    )

    deployment = executor.deploy(
        authorization.authorization_id,
        strategy="canary",
        steps=(10, 50, 100),
    )

    assert deployment.status == "deployed"
    assert [call["percentage"] for call in target.applied] == [10, 50, 100]

    with session_factory() as session:
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )
    assert [(step.percentage, step.status) for step in steps] == [
        (10, "healthy"),
        (50, "healthy"),
        (100, "healthy"),
    ]


def test_unhealthy_rollout_restores_the_previous_artifact(
    session_factory, allowed_decision
):
    with session_factory() as session:
        baseline = ArtifactRegistry(session).register(BASELINE_VERSION)
        environment = EnvironmentRegistry(session).get_or_create("production")
        EnvironmentRegistry(session).set_current_artifact(
            environment.environment_id, baseline.artifact_id
        )
        baseline_artifact_id = baseline.artifact_id
        production_id = environment.environment_id

    executor, target = make_executor(
        session_factory,
        probe=SequenceHealthProbe(
            [HealthStatus.HEALTHY, HealthStatus.UNHEALTHY]
        ),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="production",
    )

    with pytest.raises(DeploymentRolledBackError) as excinfo:
        executor.deploy(
            authorization.authorization_id,
            strategy="canary",
            steps=(10, 50, 100),
        )

    deployment_id = excinfo.value.deployment_id

    # The environment never adopted the candidate: it was restored.
    assert environment_row(
        session_factory, production_id
    ).current_artifact_id == baseline_artifact_id
    assert target.restored == [
        {"environment_id": production_id, "artifact_id": baseline_artifact_id}
    ]

    with session_factory() as session:
        deployment = DeploymentRepository(session).get_required(deployment_id)
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment_id
        )

    assert deployment.status == "rolled_back"
    assert "unhealthy" in (deployment.failure_reason or "")
    assert [(step.percentage, step.status) for step in steps] == [
        (10, "healthy"),
        (50, "unhealthy"),
        (0, "restored"),
    ]


def test_first_deployment_rolls_back_to_nothing_serving(
    session_factory, allowed_decision
):
    executor, target = make_executor(
        session_factory,
        probe=SequenceHealthProbe([HealthStatus.UNKNOWN]),
    )
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="fresh",
    )

    with pytest.raises(DeploymentRolledBackError, match="unknown"):
        executor.deploy(authorization.authorization_id)

    assert environment_row(
        session_factory, authorization.environment_id
    ).current_artifact_id is None
    assert target.restored == [
        {
            "environment_id": authorization.environment_id,
            "artifact_id": None,
        }
    ]


def test_rollout_must_end_at_100_percent(session_factory, allowed_decision):
    executor, target = make_executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="partial",
    )

    with pytest.raises(DeploymentExecutionError, match="end at 100%"):
        executor.deploy(
            authorization.authorization_id,
            strategy="canary",
            steps=(10, 50),
        )

    with pytest.raises(DeploymentExecutionError, match="Unknown rollout"):
        executor.deploy(
            authorization.authorization_id,
            strategy="blue_green",
        )

    assert target.applied == []


def test_tampered_evidence_refuses_authorization(
    session_factory, allowed_decision
):
    with session_factory() as session:
        decision = session.get(PolicyDecision, allowed_decision.decision_id)
        bundle = session.get(
            PersistedEvidenceBundle, decision.evidence_bundle_id
        )
        tampered = [dict(reference) for reference in bundle.evidence_refs]
        tampered[0]["subject_version_id"] = "attacker-version"
        bundle.evidence_refs = tampered

    executor, _target = make_executor(session_factory)

    with pytest.raises(DeploymentAuthorizationError, match="no longer verifies"):
        executor.authorize(
            decision_id=allowed_decision.decision_id,
            environment_name="staging",
        )


def test_deploy_is_idempotent_for_one_authorization(
    session_factory, allowed_decision
):
    executor, target = make_executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="idempotent",
    )

    first = executor.deploy(authorization.authorization_id)
    second = executor.deploy(authorization.authorization_id)

    assert first.deployment_id == second.deployment_id
    assert len(target.applied) == 1


def test_explicit_rollback_is_audited(session_factory, allowed_decision):
    executor, target = make_executor(session_factory)
    authorization = executor.authorize(
        decision_id=allowed_decision.decision_id,
        environment_name="rollback-env",
    )
    deployment = executor.deploy(authorization.authorization_id)

    rolled_back = rollback_deployment(
        session_factory,
        target,
        deployment_id=deployment.deployment_id,
        reason="manual rollback after incident review",
    )

    assert rolled_back.status == "rolled_back"
    assert rolled_back.failure_reason == "manual rollback after incident review"
    assert environment_row(
        session_factory, authorization.environment_id
    ).current_artifact_id is None

    with session_factory() as session:
        steps = DeploymentStepRepository(session).list_for_deployment(
            deployment.deployment_id
        )

    assert steps[-1].status == "restored"
    assert "manual rollback" in (steps[-1].detail or "")
