"""Deployment exception hierarchy.

Kept in its own module so ``deployer`` and ``rollback`` can raise the same
errors without importing each other.
"""

from __future__ import annotations


class DeploymentError(Exception):
    """Base exception for deployment failures."""


class DeploymentAuthorizationError(DeploymentError):
    """The decision does not authorize a deployment."""


class DeploymentExecutionError(DeploymentError):
    """The rollout could not be executed as requested."""


class DeploymentRolledBackError(DeploymentError):
    """The rollout failed its health check and was rolled back."""

    def __init__(self, deployment_id: str, reason: str) -> None:
        self.deployment_id = deployment_id
        self.reason = reason
        super().__init__(
            f"Deployment '{deployment_id}' was rolled back: {reason}"
        )


class DeploymentAmbiguityError(DeploymentError):
    """An external deployment outcome could not be determined.

    Raised when a persisted step is still ``applying``: the target may or may
    not have received the change, and no code path may claim success or
    restoration on the basis of that uncertainty.
    """

    def __init__(self, deployment_id: str, detail: str) -> None:
        self.deployment_id = deployment_id
        self.detail = detail
        super().__init__(
            f"Deployment '{deployment_id}' has an unresolved external "
            f"outcome: {detail}"
        )


__all__ = [
    "DeploymentAmbiguityError",
    "DeploymentAuthorizationError",
    "DeploymentError",
    "DeploymentExecutionError",
    "DeploymentRolledBackError",
]
