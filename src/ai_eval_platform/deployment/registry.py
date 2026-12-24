"""Artefact and environment registries.

An **artefact** is the immutable, digest-identified thing a deployment moves: a
specific ``AgentVersion`` plus the configuration that identifies its build. An
**environment** records which artefact is currently serving on it, which is what
makes a rollback target explicit rather than guessed.

Both registries take an open ``Session``; the caller owns the transaction.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from ai_eval_platform.storage.models import (
    DeploymentArtifact,
    DeploymentEnvironment,
)
from ai_eval_platform.storage.repositories import (
    AgentVersionRepository,
    DeploymentArtifactRepository,
    DeploymentEnvironmentRepository,
)


class DeploymentRegistryError(Exception):
    """Raised when an artefact or environment cannot be registered safely."""


def artifact_content_hash(agent_version: Any) -> str:
    """SHA-256 digest of the immutable build identity of an agent version."""
    payload = {
        "agent_version_id": agent_version.agent_version_id,
        "agent_id": agent_version.agent_id,
        "version": agent_version.version,
        "code_hash": agent_version.code_hash,
        "prompt_version": agent_version.prompt_version,
        "model_provider": agent_version.model_provider,
        "model_name": agent_version.model_name,
        "config": agent_version.config or {},
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class ArtifactRegistry:
    """Registers one immutable artefact per agent version."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def register(self, agent_version_id: str) -> DeploymentArtifact:
        agent_version = AgentVersionRepository(self._session).get(
            agent_version_id
        )

        if agent_version is None:
            raise DeploymentRegistryError(
                f"Agent version '{agent_version_id}' does not exist; no "
                "artefact can be registered for it."
            )

        digest = artifact_content_hash(agent_version)
        repository = DeploymentArtifactRepository(self._session)
        existing = repository.get_for_agent_version(agent_version_id)

        if existing is not None:
            if existing.content_hash != digest:
                raise DeploymentRegistryError(
                    f"Agent version '{agent_version_id}' was altered after its "
                    "artefact was registered; refusing to reuse the artefact."
                )
            return existing

        return repository.create(
            DeploymentArtifact(
                agent_version_id=agent_version_id,
                content_hash=digest,
                payload={
                    "agent_version_id": agent_version_id,
                    "agent_id": agent_version.agent_id,
                    "version": agent_version.version,
                    "code_hash": agent_version.code_hash,
                    "prompt_version": agent_version.prompt_version,
                    "model_provider": agent_version.model_provider,
                    "model_name": agent_version.model_name,
                },
            )
        )


class EnvironmentRegistry:
    """Named deployment targets and the artefact currently serving on them."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_or_create(self, name: str) -> DeploymentEnvironment:
        if not name or not name.strip():
            raise DeploymentRegistryError("Environment name must not be empty.")
        return DeploymentEnvironmentRepository(self._session).get_or_create(
            name.strip()
        )

    def current_artifact_id(self, environment_id: str) -> str | None:
        return DeploymentEnvironmentRepository(self._session).get_required(
            environment_id
        ).current_artifact_id

    def set_current_artifact(
        self, environment_id: str, artifact_id: str | None
    ) -> None:
        environment = DeploymentEnvironmentRepository(
            self._session
        ).get_required(environment_id)

        if artifact_id is not None:
            DeploymentArtifactRepository(self._session).get_required(
                artifact_id
            )

        environment.current_artifact_id = artifact_id
        self._session.flush()


__all__ = [
    "ArtifactRegistry",
    "DeploymentRegistryError",
    "EnvironmentRegistry",
    "artifact_content_hash",
]
