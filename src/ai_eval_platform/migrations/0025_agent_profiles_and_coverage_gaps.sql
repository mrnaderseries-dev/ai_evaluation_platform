ALTER TABLE events
    ADD COLUMN IF NOT EXISTS registration VARCHAR(16);

ALTER TABLE events
    DROP CONSTRAINT IF EXISTS ck_events_registration;

ALTER TABLE events
    ADD CONSTRAINT ck_events_registration
    CHECK (registration IS NULL OR registration = 'UNREGISTERED');

CREATE INDEX IF NOT EXISTS ix_events_run_started
    ON events (run_id)
    WHERE event_type = 'run_started';

CREATE TABLE IF NOT EXISTS agent_profiles (
    profile_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    agent_version_id VARCHAR(64) NOT NULL,
    profile_version VARCHAR(100) NOT NULL,
    content JSON NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (profile_id),
    CONSTRAINT uq_agent_profiles_version UNIQUE (agent_version_id, profile_version),
    CONSTRAINT ck_agent_profiles_content_hash CHECK (length(content_hash) = 64),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (agent_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_agent_profiles_tenant_id
    ON agent_profiles (tenant_id);

CREATE TABLE IF NOT EXISTS coverage_gap_occurrences (
    gap_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    kind VARCHAR(32) NOT NULL,
    code VARCHAR(128) NOT NULL,
    stage VARCHAR(32) NOT NULL,
    agent_version_id VARCHAR(64),
    profile_version VARCHAR(100),
    adapter_version VARCHAR(100),
    run_id VARCHAR(64),
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
    source_key VARCHAR(64) NOT NULL,
    PRIMARY KEY (gap_id),
    CONSTRAINT uq_coverage_gap_occurrences_source UNIQUE (kind, code, source_key),
    CONSTRAINT ck_coverage_gap_occurrences_kind CHECK (kind IN ('EVENT_REFUSED', 'EVENT_UNREGISTERED', 'FIELD_MISSING', 'NOT_OBSERVABLE', 'RUN_INCOMPLETE', 'EVALUATION_REFUSED', 'RUN_CONTRADICTORY', 'UNEXPLAINED_FAILURE', 'TOOL_UNDECLARED', 'TOTALS_MISMATCH')),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_coverage_gap_occurrences_tenant_id
    ON coverage_gap_occurrences (tenant_id);

CREATE INDEX IF NOT EXISTS ix_coverage_gap_occurrences_totals
    ON coverage_gap_occurrences (tenant_id, kind, code);

CREATE INDEX IF NOT EXISTS ix_coverage_gap_occurrences_run_id
    ON coverage_gap_occurrences (run_id);

CREATE OR REPLACE FUNCTION coverage_ledger_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$body$;

DROP TRIGGER IF EXISTS trg_agent_profiles_append_only ON agent_profiles;
CREATE TRIGGER trg_agent_profiles_append_only
    BEFORE UPDATE OR DELETE ON agent_profiles
    FOR EACH ROW
    EXECUTE FUNCTION coverage_ledger_append_only();

DROP TRIGGER IF EXISTS trg_coverage_gap_occurrences_append_only ON coverage_gap_occurrences;
CREATE TRIGGER trg_coverage_gap_occurrences_append_only
    BEFORE UPDATE OR DELETE ON coverage_gap_occurrences
    FOR EACH ROW
    EXECUTE FUNCTION coverage_ledger_append_only();

DROP TRIGGER IF EXISTS trg_agent_profiles_tenant_parent ON agent_profiles;
CREATE TRIGGER trg_agent_profiles_tenant_parent
    BEFORE INSERT ON agent_profiles
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'agent_version_id'
    );

DROP TRIGGER IF EXISTS trg_coverage_gap_occurrences_tenant_parent ON coverage_gap_occurrences;
CREATE TRIGGER trg_coverage_gap_occurrences_tenant_parent
    BEFORE INSERT ON coverage_gap_occurrences
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'runs', 'run_id', 'run_id'
    );
