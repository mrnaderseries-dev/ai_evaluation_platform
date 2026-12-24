"""Task 1.2 — persisted artifact fingerprints drive change detection.

The analyzer could already compare ``AgentVersionSnapshot.artifact_fingerprints``;
nothing recorded them for a version, so the trigger passed an empty mapping.
These tests prove the storage round trip and the SC-004 acceptance: a prompt or
corpus change is detected while every version field stays identical.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.planning.artifact_registry import (
    content_fingerprint,
    load_all_artifact_fingerprints,
    load_artifact_fingerprints,
    record_version_artifacts,
)
from ai_eval_platform.planning.change_analysis import (
    AgentVersionSnapshot,
    ChangeAnalyzer,
    fingerprint,
)
from ai_eval_platform.storage.models import Agent, AgentVersion
from ai_eval_platform.storage.repositories import EntityNotFoundError

from tests.release.conftest import (  # noqa: F401  (pytest fixtures)
    engine,
    session_factory,
)

AGENT_ID = "agent-artifacts"


def _add_version(session_factory, version: str) -> str:
    agent_version_id = f"{AGENT_ID}-{version}"

    with session_factory() as session:
        if session.get(Agent, AGENT_ID) is None:
            session.add(Agent(agent_id=AGENT_ID, name="Artifact Agent"))

        session.add(
            AgentVersion(
                agent_version_id=agent_version_id,
                agent_id=AGENT_ID,
                version=version,
                # Identical labels on purpose: only artifact content differs in
                # the detection tests, so nothing can be attributed to a bump.
                prompt_version="p1",
                code_hash="code-1",
                config={"retriever": {"type": "faiss"}},
            )
        )

    return agent_version_id


def _snapshot(
    agent_version_id: str, artifacts: dict[str, str]
) -> AgentVersionSnapshot:
    return AgentVersionSnapshot(
        agent_version_id=agent_version_id,
        agent_id=AGENT_ID,
        version=agent_version_id,
        code_hash="code-1",
        prompt_version="p1",
        config={"retriever": {"type": "faiss"}},
        artifact_fingerprints=artifacts,
    )


def test_recorded_content_is_stored_as_the_analyzer_digest(session_factory):
    version = _add_version(session_factory, "v1")

    digests = record_version_artifacts(
        session_factory,
        agent_version_id=version,
        artifacts={"system_prompt": "Answer with a number."},
    )

    assert digests == {"system_prompt": fingerprint("Answer with a number.")}
    assert load_artifact_fingerprints(session_factory, version) == digests


def test_recording_the_same_artifact_twice_replaces_the_digest(session_factory):
    version = _add_version(session_factory, "v1")

    record_version_artifacts(
        session_factory,
        agent_version_id=version,
        artifacts={"system_prompt": "one"},
    )
    record_version_artifacts(
        session_factory,
        agent_version_id=version,
        artifacts={"system_prompt": "two"},
    )

    assert load_artifact_fingerprints(session_factory, version) == {
        "system_prompt": fingerprint("two")
    }


def test_an_already_computed_digest_is_not_rehashed(session_factory):
    version = _add_version(session_factory, "v1")

    record_version_artifacts(
        session_factory,
        agent_version_id=version,
        artifacts={"model_weights": "sha256:deadbeef"},
    )

    assert content_fingerprint("sha256:deadbeef") == "sha256:deadbeef"
    assert load_artifact_fingerprints(session_factory, version) == {
        "model_weights": "sha256:deadbeef"
    }


def test_artifacts_cannot_be_recorded_for_a_missing_version(session_factory):
    with pytest.raises(EntityNotFoundError):
        record_version_artifacts(
            session_factory,
            agent_version_id="agent-artifacts-missing",
            artifacts={"system_prompt": "x"},
        )


def test_all_fingerprints_are_grouped_by_version(session_factory):
    first = _add_version(session_factory, "v1")
    second = _add_version(session_factory, "v2")

    record_version_artifacts(
        session_factory,
        agent_version_id=first,
        artifacts={"system_prompt": "one"},
    )
    record_version_artifacts(
        session_factory,
        agent_version_id=second,
        artifacts={"system_prompt": "two"},
    )

    grouped = load_all_artifact_fingerprints(session_factory)

    assert set(grouped) == {first, second}
    assert grouped[first] == {"system_prompt": fingerprint("one")}
    assert grouped[second] == {"system_prompt": fingerprint("two")}


def test_a_prompt_rewrite_is_detected_without_a_version_bump(session_factory):
    before = _add_version(session_factory, "v1")
    after = _add_version(session_factory, "v2")

    record_version_artifacts(
        session_factory,
        agent_version_id=before,
        artifacts={"system_prompt": "Answer with a number."},
    )
    record_version_artifacts(
        session_factory,
        agent_version_id=after,
        artifacts={"system_prompt": "Answer with a number and cite the source."},
    )

    change = ChangeAnalyzer().analyze(
        _snapshot(
            before, load_artifact_fingerprints(session_factory, before)
        ),
        _snapshot(after, load_artifact_fingerprints(session_factory, after)),
    )

    [detected] = change.changes

    assert detected.source == "artifact_diff"
    assert detected.component == "system_prompt"
    assert detected.change_type == "prompt"
    assert detected.operation == "modified"
    assert detected.before_fingerprint != detected.after_fingerprint
    assert change.completeness == "complete"


def test_a_corpus_reindex_is_detected_as_a_retriever_change(session_factory):
    before = _add_version(session_factory, "v1")
    after = _add_version(session_factory, "v2")

    record_version_artifacts(
        session_factory,
        agent_version_id=before,
        artifacts={"corpus": {"documents": 10}},
    )
    record_version_artifacts(
        session_factory,
        agent_version_id=after,
        artifacts={"corpus": {"documents": 11}},
    )

    change = ChangeAnalyzer().analyze(
        _snapshot(before, load_artifact_fingerprints(session_factory, before)),
        _snapshot(after, load_artifact_fingerprints(session_factory, after)),
    )

    [detected] = change.changes

    assert detected.source == "artifact_diff"
    assert detected.change_type == "retriever"


def test_identical_artifact_content_is_not_a_change(session_factory):
    before = _add_version(session_factory, "v1")
    after = _add_version(session_factory, "v2")

    for version in (before, after):
        record_version_artifacts(
            session_factory,
            agent_version_id=version,
            artifacts={"system_prompt": "Answer with a number."},
        )

    change = ChangeAnalyzer().analyze(
        _snapshot(before, load_artifact_fingerprints(session_factory, before)),
        _snapshot(after, load_artifact_fingerprints(session_factory, after)),
    )

    assert change.changes == ()
    assert change.completeness == "complete"


def test_an_unrecognised_artifact_is_recorded_and_reported_as_unclassified(
    session_factory,
):
    before = _add_version(session_factory, "v1")
    after = _add_version(session_factory, "v2")

    record_version_artifacts(
        session_factory,
        agent_version_id=before,
        artifacts={"custom.blob": "first"},
    )
    record_version_artifacts(
        session_factory,
        agent_version_id=after,
        artifacts={"custom.blob": "second"},
    )

    change = ChangeAnalyzer().analyze(
        _snapshot(before, load_artifact_fingerprints(session_factory, before)),
        _snapshot(after, load_artifact_fingerprints(session_factory, after)),
    )

    [detected] = change.changes

    assert detected.change_type == "unknown"
    assert any(
        "without a documented semantic mapping" in limitation
        for limitation in change.limitations
    )
    assert change.completeness == "partial"
