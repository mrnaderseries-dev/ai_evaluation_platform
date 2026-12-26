from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.schemas.agent_profile import AgentProfile

from .models import AgentProfileRecord, AgentVersion, new_id, utc_now
from .repositories import (
    EntityNotFoundError,
    RepositoryError,
    _dialect_insert,
    _tenant_scope,
)


def profile_content_hash(profile: AgentProfile) -> str:
    return content_hash(profile.model_dump(mode="json"))


class AgentProfileConflictError(RepositoryError):
    def __init__(self, agent_version_id: str) -> None:
        super().__init__(
            f"Agent version '{agent_version_id}' already has a profile under "
            "this profile version with different content. A changed profile "
            "needs a new profile version."
        )


class AgentProfileRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, agent_version_id: str, profile: AgentProfile) -> AgentProfileRecord:
        version = self.session.get(AgentVersion, agent_version_id)

        if version is None:
            raise EntityNotFoundError(
                f"Agent version '{agent_version_id}' does not exist."
            )

        digest = profile_content_hash(profile)
        self.session.execute(
            _dialect_insert(self.session)(AgentProfileRecord)
            .values(
                profile_id=new_id(),
                tenant_id=version.tenant_id,
                agent_version_id=agent_version_id,
                profile_version=profile.profile_version,
                content=profile.model_dump(mode="json"),
                content_hash=digest,
                created_at=utc_now(),
            )
            .on_conflict_do_nothing(
                index_elements=["agent_version_id", "profile_version"]
            )
        )
        stored = self._row(agent_version_id, profile.profile_version)

        if stored is None:
            raise RepositoryError(
                f"The profile of agent version '{agent_version_id}' was not "
                "available after persistence."
            )
        if stored.content_hash != digest:
            raise AgentProfileConflictError(agent_version_id)
        return stored

    def get(
        self,
        agent_version_id: str,
        profile_version: str,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> AgentProfile | None:
        row = self._row(
            agent_version_id, profile_version, tenant_id=tenant_id, unowned=unowned
        )
        return None if row is None else AgentProfile.model_validate(row.content)

    def latest_version(self, agent_version_id: str) -> str | None:
        return self.session.scalar(
            select(AgentProfileRecord.profile_version)
            .where(AgentProfileRecord.agent_version_id == agent_version_id)
            .order_by(
                AgentProfileRecord.created_at.desc(),
                AgentProfileRecord.profile_version.desc(),
            )
            .limit(1)
        )

    def _row(
        self,
        agent_version_id: str,
        profile_version: str,
        *,
        tenant_id: str | None = None,
        unowned: bool = False,
    ) -> AgentProfileRecord | None:
        statement = select(AgentProfileRecord).where(
            AgentProfileRecord.agent_version_id == agent_version_id,
            AgentProfileRecord.profile_version == profile_version,
        )
        return self.session.scalar(
            _tenant_scope(statement, AgentProfileRecord, tenant_id, unowned)
        )


__all__ = [
    "AgentProfileConflictError",
    "AgentProfileRepository",
    "profile_content_hash",
]
