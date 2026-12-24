-- 0014_tenant_ownership.sql: tenant-owned columns and parent/child guards.
--
-- Every column is nullable. NULL means "unowned legacy row", never "visible to
-- every tenant". This migration deliberately does not backfill: assigning an
-- existing row to a tenant is a policy decision, and the repository refuses to
-- guess it. The safe default is that legacy rows stay invisible to every
-- tenant-scoped reader until an operator records an ownership attestation and
-- runs the documented backfill.
--
-- New rows written through the API, the worker and the ingestion projection
-- carry the owner from their verified parent. The triggers below are the
-- database-level backstop: a tenant-owned child may not point at a parent from
-- another tenant, and may not attach to a parent that is still unowned.

ALTER TABLE agents
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_agents_tenant_id ON agents (tenant_id);

ALTER TABLE agent_versions
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_agent_versions_tenant_id ON agent_versions (tenant_id);

ALTER TABLE runs
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_runs_tenant_id ON runs (tenant_id);

ALTER TABLE events
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_events_tenant_id ON events (tenant_id);

ALTER TABLE event_observations
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_event_observations_tenant_id
    ON event_observations (tenant_id);

ALTER TABLE persisted_signals
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_persisted_signals_tenant_id
    ON persisted_signals (tenant_id);

ALTER TABLE datasets
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_datasets_tenant_id ON datasets (tenant_id);

ALTER TABLE dataset_versions
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_dataset_versions_tenant_id
    ON dataset_versions (tenant_id);

ALTER TABLE evaluation_cases
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evaluation_cases_tenant_id
    ON evaluation_cases (tenant_id);

ALTER TABLE evaluation_runs
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_tenant_id
    ON evaluation_runs (tenant_id);

ALTER TABLE evaluation_results
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evaluation_results_tenant_id
    ON evaluation_results (tenant_id);

ALTER TABLE evaluation_plans
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evaluation_plans_tenant_id
    ON evaluation_plans (tenant_id);

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_plan_executions_tenant_id
    ON plan_executions (tenant_id);

ALTER TABLE evidence_bundles
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evidence_bundles_tenant_id
    ON evidence_bundles (tenant_id);

ALTER TABLE policy_decisions
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_policy_decisions_tenant_id
    ON policy_decisions (tenant_id);

ALTER TABLE differential_analyses
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_differential_analyses_tenant_id
    ON differential_analyses (tenant_id);

ALTER TABLE root_cause_analyses
    ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(64)
    REFERENCES tenants (tenant_id) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_root_cause_analyses_tenant_id
    ON root_cause_analyses (tenant_id);

CREATE OR REPLACE FUNCTION enforce_tenant_parent()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
DECLARE
    parent_tenant VARCHAR(64);
    parent_id VARCHAR(128);
BEGIN
    IF NEW.tenant_id IS NULL THEN
        RETURN NEW;
    END IF;

    parent_id := to_jsonb(NEW) ->> TG_ARGV[2];

    IF parent_id IS NULL THEN
        RETURN NEW;
    END IF;

    EXECUTE format(
        'SELECT tenant_id FROM %I WHERE %I = $1',
        TG_ARGV[0],
        TG_ARGV[1]
    )
    INTO parent_tenant
    USING parent_id;

    IF parent_tenant IS NULL THEN
        RAISE EXCEPTION
            'tenant-owned row cannot reference an unowned parent (%)',
            TG_TABLE_NAME;
    END IF;

    IF parent_tenant <> NEW.tenant_id THEN
        RAISE EXCEPTION
            'cross-tenant parent reference refused on %', TG_TABLE_NAME;
    END IF;

    RETURN NEW;
END;
$body$;

DROP TRIGGER IF EXISTS trg_events_tenant_parent ON events;
CREATE TRIGGER trg_events_tenant_parent
    BEFORE INSERT OR UPDATE ON events
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent('runs', 'run_id', 'run_id');

DROP TRIGGER IF EXISTS trg_observations_tenant_parent ON event_observations;
CREATE TRIGGER trg_observations_tenant_parent
    BEFORE INSERT OR UPDATE ON event_observations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent('runs', 'run_id', 'run_id');

DROP TRIGGER IF EXISTS trg_dataset_versions_tenant_parent ON dataset_versions;
CREATE TRIGGER trg_dataset_versions_tenant_parent
    BEFORE INSERT OR UPDATE ON dataset_versions
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent('datasets', 'dataset_id', 'dataset_id');

DROP TRIGGER IF EXISTS trg_cases_tenant_parent ON evaluation_cases;
CREATE TRIGGER trg_cases_tenant_parent
    BEFORE INSERT OR UPDATE ON evaluation_cases
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'dataset_versions', 'dataset_version_id', 'dataset_version_id'
    );

DROP TRIGGER IF EXISTS trg_evaluation_runs_tenant_parent ON evaluation_runs;
CREATE TRIGGER trg_evaluation_runs_tenant_parent
    BEFORE INSERT OR UPDATE ON evaluation_runs
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'agent_version_id'
    );

DROP TRIGGER IF EXISTS trg_evaluation_results_tenant_parent ON evaluation_results;
CREATE TRIGGER trg_evaluation_results_tenant_parent
    BEFORE INSERT OR UPDATE ON evaluation_results
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_runs', 'evaluation_run_id', 'evaluation_run_id'
    );

DROP TRIGGER IF EXISTS trg_plan_executions_tenant_parent ON plan_executions;
CREATE TRIGGER trg_plan_executions_tenant_parent
    BEFORE INSERT OR UPDATE ON plan_executions
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_plans', 'plan_id', 'plan_id'
    );

DROP TRIGGER IF EXISTS trg_bundles_tenant_parent ON evidence_bundles;
CREATE TRIGGER trg_bundles_tenant_parent
    BEFORE INSERT OR UPDATE ON evidence_bundles
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'plan_executions', 'execution_id', 'execution_id'
    );

DROP TRIGGER IF EXISTS trg_decisions_tenant_parent ON policy_decisions;
CREATE TRIGGER trg_decisions_tenant_parent
    BEFORE INSERT OR UPDATE ON policy_decisions
    FOR EACH ROW
    WHEN (NEW.tenant_id IS NOT NULL AND NEW.evidence_bundle_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evidence_bundles', 'bundle_id', 'evidence_bundle_id'
    );
