"""Rollback execution.

A rollback restores the artefact that was serving on the environment *before*
the deployment started. It is itself an audited deployment step, never an
out-of-band manual change.

Ordering matters:

1. the transition ``in_progress/pending/deployed/failed -> rolled_back`` is
   claimed with a compare-and-swap, so a rollback cannot race a promotion
   (whoever wins the row decides the final state);
2. only then is the external target restored — if restoration raises, the
   transaction is rolled back and the deployment is **not** marked rolled back;
3. the environment row and a ``restored`` step are written in the same
   transaction.

Ambiguous external outcomes are never papered over: if a rollout step is still
``applying`` the target may or may not have the change, and the caller must
explicitly confirm that uncertainty before this function will claim a
restoration.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Protocol

from sqlalchemy import update

from ai_eval_platform.storage.models import Deployment, DeploymentStep, utc_now
from ai_eval_platform.storage.repositories import (
    DeploymentEnvironmentRepository,
    DeploymentRepository,
    DeploymentStepRepository,
)

from .errors import DeploymentAmbiguityError
from .health import HealthStatus

_ACTIVE_STATUSES: tuple[str, ...] = (
    "pending",
    "in_progress",
    "deployed",
    "failed",
)


class RollbackTarget(Protocol):
    def restore(
        self,
        *,
        environment_id: str,
        artifact_id: str | None,
    ) -> None: ...


def rollback_deployment(
    session_factory: Callable[[], Any],
    target: RollbackTarget,
    *,
    deployment_id: str,
    reason: str,
    clock: Callable[[], datetime] | None = None,
    confirm_ambiguous: bool = False,
) -> Any:
    """Restore the environment's previous artefact and record the rollback."""
    now = (clock or utc_now)()

    with session_factory() as session:
        deployment = DeploymentRepository(session).get_required(deployment_id)

        if deployment.status == "rolled_back":
            # Idempotent: a repeated rollback request changes nothing and does
            # not touch the target again.
            return deployment

        ambiguous_steps = [
            step
            for step in DeploymentStepRepository(session).list_for_deployment(
                deployment_id
            )
            if step.status == "applying"
        ]

        if ambiguous_steps and not confirm_ambiguous:
            raise DeploymentAmbiguityError(
                deployment_id,
                "rollout step(s) "
                + ", ".join(
                    f"#{step.sequence} at {step.percentage}%"
                    for step in ambiguous_steps
                )
                + " were interrupted while applying; their external outcome is "
                "unknown, so no restoration can be claimed without explicit "
                "confirmation.",
            )

        # Claim the transition first: the row lock serialises this against a
        # concurrent promotion.
        claimed = session.execute(
            update(Deployment)
            .where(
                Deployment.deployment_id == deployment_id,
                Deployment.status != "rolled_back",
            )
            .values(
                status="rolled_back",
                completed_at=now,
                failure_reason=reason,
            )
        ).rowcount

        if claimed == 0:
            session.expire_all()
            return DeploymentRepository(session).get_required(deployment_id)

        session.expire_all()
        deployment = DeploymentRepository(session).get_required(deployment_id)
        environment = DeploymentEnvironmentRepository(session).get_required(
            deployment.environment_id
        )
        previous_artifact_id = deployment.previous_artifact_id

        # Restore before committing: if the target refuses, this transaction
        # rolls back and the deployment stays un-restored rather than being
        # reported as successfully rolled back.
        target.restore(
            environment_id=deployment.environment_id,
            artifact_id=previous_artifact_id,
        )

        environment.current_artifact_id = previous_artifact_id

        DeploymentStepRepository(session).create(
            DeploymentStep(
                deployment_id=deployment_id,
                sequence=DeploymentStepRepository(session).next_sequence(
                    deployment_id
                ),
                percentage=0,
                status="restored",
                health_status=(
                    HealthStatus.UNHEALTHY.value
                    if ambiguous_steps
                    else HealthStatus.UNKNOWN.value
                ),
                artifact_id=deployment.artifact_id,
                detail=(
                    f"Restored artifact {previous_artifact_id!r}. "
                    f"Reason: {reason}"
                    + (
                        " Uncertain step(s) confirmed by the operator: "
                        + ", ".join(
                            f"#{step.sequence}" for step in ambiguous_steps
                        )
                        if ambiguous_steps
                        else ""
                    )
                ),
                started_at=now,
                completed_at=now,
            )
        )

        session.flush()
        return DeploymentRepository(session).get_required(deployment_id)


__all__ = ["RollbackTarget", "rollback_deployment"]
