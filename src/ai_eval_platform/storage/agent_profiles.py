from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ai_eval_platform.evaluation.manifest import content_hash
from ai_eval_platform.schemas.agent_profile import (
    AgentProfile,
    StoredAgentProfile,
    ToolEffect,
    WriteHandling,
)

from .event_limits import RunLimits
from .models import AgentProfileRecord, AgentVersion, new_id, utc_now
from .repositories import (
    EntityNotFoundError,
    RepositoryError,
    _dialect_insert,
    _tenant_scope,
)


def profile_content(profile: AgentProfile) -> dict[str, Any]:
    content = profile.model_dump(mode="json")

    for values, names in (
        (content, ("adapter_version", "write_handling")),
        (content["limits"], ("max_events", "max_payload_bytes")),
    ):
        for name in names:
            if values[name] is None:
                del values[name]

    return content


def profile_content_hash(profile: AgentProfile) -> str:
    return content_hash(profile_content(profile))


WRITE_HANDLING_VALUES = frozenset(item.value for item in WriteHandling)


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
                content=profile_content(profile),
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

    def latest(self, agent_version_id: str) -> StoredAgentProfile | None:
        row = self.session.execute(
            self._newest(
                agent_version_id,
                AgentProfileRecord.content,
                AgentProfileRecord.content_hash,
            )
        ).first()
        return (
            None
            if row is None
            else StoredAgentProfile(
                profile=AgentProfile.model_validate(row[0]), content_hash=row[1]
            )
        )

    def latest_version(self, agent_version_id: str) -> str | None:
        return self.session.scalar(
            self._newest(agent_version_id, AgentProfileRecord.profile_version)
        )

    def latest_versions(self, agent_version_id: str) -> tuple[str | None, str | None]:
        row = self.session.execute(
            self._newest(
                agent_version_id,
                AgentProfileRecord.profile_version,
                AgentProfileRecord.content,
            )
        ).first()
        return (None, None) if row is None else (row[0], row[1].get("adapter_version"))

    def latest_tool_names(self, agent_version_id: str) -> frozenset[str] | None:
        content = self.session.scalar(
            self._newest(agent_version_id, AgentProfileRecord.content)
        )

        if content is None:
            return None
        return frozenset(tool["name"] for tool in content.get("tools") or ())

    def unhandled_write_tools(self, agent_version_id: str) -> tuple[str, ...]:
        content = self.session.scalar(
            self._newest(agent_version_id, AgentProfileRecord.content)
        )

        if content is None or content.get("write_handling") in WRITE_HANDLING_VALUES:
            return ()
        return tuple(
            sorted(
                tool["name"]
                for tool in content.get("tools") or ()
                if tool.get("effect") != ToolEffect.READ.value
            )
        )

    def latest_limits(self, agent_version_id: str) -> RunLimits:
        content = self.session.scalar(
            self._newest(agent_version_id, AgentProfileRecord.content)
        )
        limits = (content or {}).get("limits") or {}
        return RunLimits(
            max_events=limits.get("max_events"),
            max_payload_bytes=limits.get("max_payload_bytes"),
        )

    @staticmethod
    def _newest(agent_version_id: str, *columns: Any) -> Any:
        return (
            select(*columns)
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
    "profile_content",
    "profile_content_hash",
]
