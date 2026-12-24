"""Deployment execution, rollout health and rollback.

An ``allowed`` policy decision is only an authorization: nothing moves until
``DeploymentExecutor.authorize`` has verified the decision, its evidence bundle
and its policy hash, and ``DeploymentExecutor.deploy`` has actually applied the
artefact and observed a healthy rollout.
"""

from .deployer import (
    DEFAULT_CANARY_STEPS,
    DeploymentExecutor,
    DeploymentTarget,
    RecordingDeploymentTarget,
)
from .errors import (
    DeploymentAmbiguityError,
    DeploymentAuthorizationError,
    DeploymentError,
    DeploymentExecutionError,
    DeploymentRolledBackError,
)
from .health import (
    CallableHealthProbe,
    HealthCheckResult,
    HealthProbe,
    HealthStatus,
    SequenceHealthProbe,
    StaticHealthProbe,
    probe_is_healthy,
)
from .registry import (
    ArtifactRegistry,
    DeploymentRegistryError,
    EnvironmentRegistry,
    artifact_content_hash,
)
from .rollback import RollbackTarget, rollback_deployment

__all__ = [
    "ArtifactRegistry",
    "CallableHealthProbe",
    "DEFAULT_CANARY_STEPS",
    "DeploymentAmbiguityError",
    "DeploymentAuthorizationError",
    "DeploymentError",
    "DeploymentExecutionError",
    "DeploymentExecutor",
    "DeploymentRegistryError",
    "DeploymentRolledBackError",
    "DeploymentTarget",
    "EnvironmentRegistry",
    "HealthCheckResult",
    "HealthProbe",
    "HealthStatus",
    "RecordingDeploymentTarget",
    "RollbackTarget",
    "SequenceHealthProbe",
    "StaticHealthProbe",
    "artifact_content_hash",
    "probe_is_healthy",
    "rollback_deployment",
]
