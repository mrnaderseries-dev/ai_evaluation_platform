"""Record and read the artifact fingerprints change analysis compares.

Why this exists
---------------
``ChangeAnalyzer`` can already detect a prompt rewrite, an edited tool schema or
a re-indexed corpus *without* a version bump, but only if the two snapshots
carry ``artifact_fingerprints``. Nothing produced them: ``agent_versions`` has
no fingerprint column, so the change trigger had nothing to read and passed an
empty mapping — which the analyzer honestly reported as "artifact changes are
not observable".

This module is the producer and the reader for
``agent_version_artifacts``. It stores digests, never content: the platform
compares whether two versions' artifacts are the same bytes, it does not need
to keep the bytes (and storing prompt text or model weights would be a new data
retention problem rather than a change-detection improvement).

What counts as a fingerprint
----------------------------
:func:`content_fingerprint` accepts either artifact content (hashed here with
the analyzer's own function, so recorded and ad-hoc digests are comparable) or
an already-computed ``sha256:...`` digest (kept verbatim, for producers that
hash out of band, e.g. after uploading weights to object storage). The prefix is
the discriminator, and it is the same prefix :func:`change_analysis.fingerprint`
emits.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ai_eval_platform.storage.repositories import (
    AgentVersionArtifactRepository,
    AgentVersionRepository,
    EntityNotFoundError,
)

from .change_analysis import fingerprint

#: Prefix ``change_analysis.fingerprint`` emits; a value carrying it is treated
#: as a digest rather than as content to hash.
DIGEST_PREFIX = "sha256:"


def content_fingerprint(content: Any) -> str:
    """Return the fingerprint of one artifact's content.

    A string that already looks like ``sha256:<hex>`` is a digest and is
    returned unchanged. Everything else is hashed with the analyzer's own
    function, so a recorded digest and an ad-hoc one compare equal when the
    content is equal.
    """
    if isinstance(content, str) and content.startswith(DIGEST_PREFIX):
        return content

    return fingerprint(content)


def _record_in_session(
    session: Any,
    *,
    agent_version_id: str,
    digests: Mapping[str, str],
    sizes: Mapping[str, int] | None,
) -> None:
    if AgentVersionRepository(session).get(agent_version_id) is None:
        raise EntityNotFoundError(
            f"Agent version '{agent_version_id}' does not exist; artifacts "
            "cannot be recorded for a version that was never registered."
        )

    AgentVersionArtifactRepository(session).upsert_many(
        agent_version_id,
        dict(digests),
        sizes=(None if sizes is None else dict(sizes)),
    )


def record_version_artifacts(
    session_factory: Callable[[], Any],
    *,
    agent_version_id: str,
    artifacts: Mapping[str, Any],
    sizes: Mapping[str, int] | None = None,
    session: Any | None = None,
) -> dict[str, str]:
    """Persist one digest per named artifact of an agent version.

    ``artifacts`` maps an artifact name (``system_prompt``, ``tool_schemas``,
    ``chunk_manifest.json``, ``uv.lock``, ...) to its content or to an
    already-computed digest. Names are classified later by
    :func:`change_analysis.classify_artifact`, so an unrecognised name is stored
    as-is rather than rejected: losing the fact that *something* changed would
    be worse than recording it as an unclassified artifact.

    Returns the digests that were written, keyed by artifact name.
    """
    if not agent_version_id.strip():
        raise ValueError("agent_version_id must not be empty")

    digests = {
        str(name): content_fingerprint(content)
        for name, content in artifacts.items()
    }

    if session is not None:
        _record_in_session(
            session,
            agent_version_id=agent_version_id,
            digests=digests,
            sizes=sizes,
        )
        return digests

    with session_factory() as opened:
        _record_in_session(
            opened,
            agent_version_id=agent_version_id,
            digests=digests,
            sizes=sizes,
        )

    return digests


def load_artifact_fingerprints(
    session_factory: Callable[[], Any],
    agent_version_id: str,
) -> dict[str, str]:
    """Return the recorded digests of one agent version (empty when none)."""
    with session_factory() as session:
        return AgentVersionArtifactRepository(session).fingerprints_for(
            agent_version_id
        )


def load_all_artifact_fingerprints(
    session_factory: Callable[[], Any],
) -> dict[str, dict[str, str]]:
    """Return every version's digests, grouped by agent version id."""
    with session_factory() as session:
        return AgentVersionArtifactRepository(session).all_fingerprints()


__all__ = [
    "DIGEST_PREFIX",
    "content_fingerprint",
    "load_all_artifact_fingerprints",
    "load_artifact_fingerprints",
    "record_version_artifacts",
]
