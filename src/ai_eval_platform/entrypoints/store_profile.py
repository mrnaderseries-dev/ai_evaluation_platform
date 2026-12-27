"""Operator command that stores one agent profile from a JSON file.

It checks the whole file first, writes in one transaction and never overwrites
a profile version.

Usage::

    ai-eval-platform-store-profile --tenant-id <tenant-id> \
        --agent-version-id <agent-version-id> --file profile.json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from ai_eval_platform.infrastructure.config import (
    RuntimeConfigurationError,
    load_settings,
)
from ai_eval_platform.infrastructure.json_file import JsonFileError, read_json_object
from ai_eval_platform.schemas.agent_profile import AgentProfile
from ai_eval_platform.storage.agent_profiles import (
    AgentProfileConflictError,
    AgentProfileRepository,
)
from ai_eval_platform.storage.postgres import session_scope
from ai_eval_platform.storage.repositories import AgentVersionRepository

PROGRAM = "ai-eval-platform-store-profile"


class ProfileRefused(ValueError):
    pass


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog=PROGRAM, description="Store one agent profile from a JSON file."
    )
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--agent-version-id", required=True)
    parser.add_argument("--file", type=Path, required=True)
    return parser.parse_args(argv)


def _profile(path: Path) -> AgentProfile:
    try:
        return AgentProfile.model_validate(read_json_object(path))
    except JsonFileError as exc:
        raise ProfileRefused(str(exc)) from None
    except ValidationError as exc:
        found = exc.errors(include_input=False, include_url=False, include_context=False)
        raise ProfileRefused(
            "; ".join(
                f"{'.'.join(map(str, item['loc'])) or 'the profile'}: {item['msg']}"
                for item in found
            )
        ) from None


def _store(tenant_id: str, agent_version_id: str, profile: AgentProfile) -> str:
    with session_scope() as session:
        version = AgentVersionRepository(session).get(
            agent_version_id, tenant_id=tenant_id
        )

        if version is None:
            raise ProfileRefused("the agent version does not exist for this tenant")

        profiles = AgentProfileRepository(session)

        if profiles.get(agent_version_id, profile.profile_version) is not None:
            raise ProfileRefused(
                "the agent version already has this profile version; it is never overwritten"
            )

        stored = profiles.create(agent_version_id, profile)
        unhandled = profiles.unhandled_write_tools(agent_version_id)
        lines = [f"profile_id={stored.profile_id} content_hash={stored.content_hash}"]

        if unhandled:
            lines.append(
                "an evaluation of this version is refused until a profile declares "
                f"write_handling for: {', '.join(unhandled)}"
            )
        return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        profile = _profile(arguments.file)
    except ProfileRefused as exc:
        print(f"{PROGRAM}: refused, nothing was written: {exc}", file=sys.stderr)
        return 1

    try:
        load_settings(require_database=True)
    except RuntimeConfigurationError as exc:
        print(f"{PROGRAM}: configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        stored = _store(arguments.tenant_id, arguments.agent_version_id, profile)
    except (ProfileRefused, AgentProfileConflictError) as exc:
        print(f"{PROGRAM}: refused, nothing was written: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"{PROGRAM}: operation failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    print(stored)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
