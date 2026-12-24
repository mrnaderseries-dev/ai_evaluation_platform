-- Task 1.2: artifact fingerprints per agent version.
--
-- Version strings are labels; a fingerprint is the content behind the label.
-- Change analysis could already compare fingerprints, but nothing recorded
-- them: ``agent_versions`` has no fingerprint column, so the trigger passed an
-- empty mapping and a rewritten prompt or a re-indexed corpus was invisible
-- unless somebody also bumped ``prompt_version``.
--
-- One row per (version, artifact name):
--
--   * ``artifact_name``  — the producer's name for the artifact
--                          (``system_prompt``, ``tool_schemas``,
--                          ``chunk_manifest.json``, ``uv.lock``, ...);
--   * ``fingerprint``    — the ``sha256:<hex>`` digest the analyzer compares;
--                          content itself is deliberately not stored;
--   * ``size_bytes``     — optional, informational only (never compared).
--
-- Re-recording the same name replaces the digest instead of appending: change
-- analysis compares two versions' current content, so history is what the
-- events table is for, not this one.
--
-- Repeatability: CREATE TABLE / INDEX IF NOT EXISTS. Additive only; no existing
-- table or row is touched, and a database with no fingerprints behaves exactly
-- as before (the analyzer reports artifacts as unobservable).

CREATE TABLE IF NOT EXISTS agent_version_artifacts (
    artifact_record_id VARCHAR(64) PRIMARY KEY,
    agent_version_id VARCHAR(64) NOT NULL
        REFERENCES agent_versions (agent_version_id) ON DELETE CASCADE,
    artifact_name VARCHAR(255) NOT NULL,
    fingerprint VARCHAR(128) NOT NULL,
    size_bytes INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_agent_version_artifact
        UNIQUE (agent_version_id, artifact_name)
);

-- The trigger reads every version's digests in one sweep, and the per-version
-- lookup is the primary access path. Names match the ORM's generated index
-- names so the migration-built schema and the metadata-built schema agree.
CREATE INDEX IF NOT EXISTS ix_agent_version_artifacts_agent_version_id
    ON agent_version_artifacts (agent_version_id);

CREATE INDEX IF NOT EXISTS ix_agent_version_artifacts_fingerprint
    ON agent_version_artifacts (fingerprint);
