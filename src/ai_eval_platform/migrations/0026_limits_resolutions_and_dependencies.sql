ALTER TABLE events
    ADD COLUMN IF NOT EXISTS derived_from JSON;

ALTER TABLE runs
    ADD COLUMN IF NOT EXISTS event_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE runs
    ADD COLUMN IF NOT EXISTS events_refused_by_limit BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE runs
    DROP CONSTRAINT IF EXISTS ck_runs_event_count;

ALTER TABLE runs
    ADD CONSTRAINT ck_runs_event_count CHECK (event_count >= 0);

UPDATE runs
    SET event_count = counted.stored
    FROM (
        SELECT run_id, count(*) AS stored
        FROM events
        WHERE producer_id IS DISTINCT FROM 'worker'
            OR event_type NOT IN ('run_started', 'run_completed', 'run_failed')
        GROUP BY run_id
    ) AS counted
    WHERE runs.run_id = counted.run_id;

CREATE INDEX IF NOT EXISTS ix_agent_profiles_newest
    ON agent_profiles (agent_version_id, created_at, profile_version);

CREATE INDEX IF NOT EXISTS ix_coverage_gap_occurrences_states
    ON coverage_gap_occurrences (agent_version_id, kind, code, occurred_at);

CREATE TABLE IF NOT EXISTS coverage_gap_resolutions (
    resolution_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    agent_version_id VARCHAR(64) NOT NULL,
    kind VARCHAR(32) NOT NULL,
    code VARCHAR(128) NOT NULL,
    resolution VARCHAR(32) NOT NULL,
    reason VARCHAR(500) NOT NULL,
    resolved_by VARCHAR(255) NOT NULL,
    resolved_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (resolution_id),
    CONSTRAINT ck_coverage_gap_resolutions_kind CHECK (kind IN ('EVENT_REFUSED', 'EVENT_UNREGISTERED', 'FIELD_MISSING', 'NOT_OBSERVABLE', 'RUN_INCOMPLETE', 'EVALUATION_REFUSED', 'RUN_CONTRADICTORY', 'UNEXPLAINED_FAILURE', 'TOOL_UNDECLARED', 'TOTALS_MISMATCH')),
    CONSTRAINT ck_coverage_gap_resolutions_resolution CHECK (resolution IN ('FIX_AGENT', 'FIX_ADAPTER', 'EXTEND_CONTRACT', 'CORRECT_REFUSAL', 'NOT_NOW')),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (agent_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_coverage_gap_resolutions_tenant_id
    ON coverage_gap_resolutions (tenant_id);

CREATE INDEX IF NOT EXISTS ix_coverage_gap_resolutions_latest
    ON coverage_gap_resolutions (agent_version_id, kind, code, resolved_at);

DROP TRIGGER IF EXISTS trg_coverage_gap_resolutions_append_only ON coverage_gap_resolutions;
CREATE TRIGGER trg_coverage_gap_resolutions_append_only
    BEFORE UPDATE OR DELETE ON coverage_gap_resolutions
    FOR EACH ROW
    EXECUTE FUNCTION coverage_ledger_append_only();

DROP TRIGGER IF EXISTS trg_coverage_gap_resolutions_tenant_parent ON coverage_gap_resolutions;
CREATE TRIGGER trg_coverage_gap_resolutions_tenant_parent
    BEFORE INSERT ON coverage_gap_resolutions
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'agent_version_id'
    );
