-- 0017_agent_version_parent.sql: explicit predecessor for an agent version.
--
-- ``parent_version_id`` records which registered version baseline a version
-- should be compared against. NULL keeps the historical fallback: the
-- predecessor is inferred from registration time. The self-reference is
-- nullable and uses ON DELETE SET NULL, so existing rows are unchanged and
-- deleting a parent does not delete its descendants.
--
-- Repeatability (deliberate): ADD COLUMN IF NOT EXISTS and
-- CREATE INDEX IF NOT EXISTS. Additive only.

ALTER TABLE agent_versions
    ADD COLUMN IF NOT EXISTS parent_version_id VARCHAR(64)
    REFERENCES agent_versions (agent_version_id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_agent_versions_parent_version_id
    ON agent_versions (parent_version_id);
