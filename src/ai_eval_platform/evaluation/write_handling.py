from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ai_eval_platform.storage.agent_profiles import AgentProfileRepository

MAX_NAMED_TOOLS = 5


def write_handling_refusal(
    session: Any, agent_version_ids: Iterable[str]
) -> str | None:
    profiles = AgentProfileRepository(session)

    for agent_version_id in agent_version_ids:
        tools = profiles.unhandled_write_tools(agent_version_id)

        if not tools:
            continue

        named = ", ".join(tools[:MAX_NAMED_TOOLS])
        more = len(tools) - MAX_NAMED_TOOLS
        return (
            f"The newest profile of agent version '{agent_version_id}' names "
            f"WRITE tools ({named}{f' and {more} more' if more > 0 else ''}) "
            "but does not say how their writes are kept away from real data. "
            "Register a new profile version with write_handling STAND_IN or "
            "ISOLATED_COPY. A tool without a declared effect counts as WRITE."
        )

    return None


__all__ = ["write_handling_refusal"]
