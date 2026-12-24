-- Phase 1: the release-evaluation vertical slice.
--
-- Adds the durable plan, the plan execution, and the immutable evidence
-- snapshot, and lets a policy decision point at a snapshot instead of a run.
--
-- NOTE: like 0001-0004 this is a *patch* over the schema produced by
-- `Base.metadata.create_all()`; no migration in this repository creates the
-- base tables. It has NOT been executed against a live PostgreSQL server in
-- this environment (no DATABASE_URL). See deepseek_2.md, section "Limitations".

CREATE TABLE IF NOT EXISTS evaluation_plans (
    plan_id                 VARCHAR(128) PRIMARY KEY,
    agent_id                VARCHAR(64)  NOT NULL,
    agent_type              VARCHAR(100) NOT NULL,
    from_agent_version_id   VARCHAR(64)  NOT NULL,
    to_agent_version_id     VARCHAR(64)  NOT NULL,
    change_id               VARCHAR(128) NOT NULL,
    strategy_name           VARCHAR(255) NOT NULL,
    strategy_version        VARCHAR(100) NOT NULL,
    policy_version          VARCHAR(100) NOT NULL,
    status                  VARCHAR(32)  NOT NULL DEFAULT 'planned',
    content_hash            VARCHAR(64)  NOT NULL,
    plan_payload            JSON         NOT NULL DEFAULT '{}',
    created_at              TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at              TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    CONSTRAINT ck_evaluation_plan_status
        CHECK (status IN ('planned', 'executing', 'executed', 'failed'))
);

CREATE INDEX IF NOT EXISTS ix_evaluation_plans_agent_id
    ON evaluation_plans (agent_id);
CREATE INDEX IF NOT EXISTS ix_evaluation_plans_status
    ON evaluation_plans (status);
CREATE INDEX IF NOT EXISTS ix_evaluation_plans_agent_created
    ON evaluation_plans (agent_id, created_at);
CREATE INDEX IF NOT EXISTS ix_evaluation_plans_change
    ON evaluation_plans (change_id);

CREATE TABLE IF NOT EXISTS plan_executions (
    execution_id        VARCHAR(64) PRIMARY KEY,
    plan_id             VARCHAR(128) NOT NULL
        REFERENCES evaluation_plans (plan_id) ON DELETE CASCADE,
    status              VARCHAR(32) NOT NULL DEFAULT 'running',
    idempotency_key     VARCHAR(255),
    started_at          TIMESTAMP WITH TIME ZONE,
    completed_at        TIMESTAMP WITH TIME ZONE,
    evaluation_run_ids  JSON NOT NULL DEFAULT '[]',
    error_type          VARCHAR(255),
    error_message       TEXT,
    created_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    CONSTRAINT ck_plan_execution_status
        CHECK (status IN ('running', 'completed', 'failed'))
);

CREATE INDEX IF NOT EXISTS ix_plan_executions_plan_id
    ON plan_executions (plan_id);
CREATE INDEX IF NOT EXISTS ix_plan_executions_status
    ON plan_executions (status);
CREATE INDEX IF NOT EXISTS ix_plan_executions_plan
    ON plan_executions (plan_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_executions_idempotency_key
    ON plan_executions (idempotency_key);

CREATE TABLE IF NOT EXISTS evidence_bundles (
    bundle_id             VARCHAR(64) PRIMARY KEY,
    schema_version        VARCHAR(16) NOT NULL DEFAULT '1.0',
    plan_id               VARCHAR(128) NOT NULL
        REFERENCES evaluation_plans (plan_id) ON DELETE RESTRICT,
    execution_id          VARCHAR(64) NOT NULL
        REFERENCES plan_executions (execution_id) ON DELETE RESTRICT,
    system_id             VARCHAR(255) NOT NULL,
    candidate_version_id  VARCHAR(64) NOT NULL,
    baseline_version_id   VARCHAR(64),
    evidence_refs         JSON NOT NULL DEFAULT '[]',
    context               JSON NOT NULL DEFAULT '{}',
    content_hash          VARCHAR(64) NOT NULL,
    created_at            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_evidence_bundles_plan_id
    ON evidence_bundles (plan_id);
CREATE INDEX IF NOT EXISTS ix_evidence_bundles_execution_id
    ON evidence_bundles (execution_id);
CREATE INDEX IF NOT EXISTS ix_evidence_bundles_plan
    ON evidence_bundles (plan_id, created_at);

-- A decision may now concern a change release rather than a single run.
ALTER TABLE policy_decisions ADD COLUMN IF NOT EXISTS plan_id VARCHAR(64);
ALTER TABLE policy_decisions ADD COLUMN IF NOT EXISTS evidence_bundle_id VARCHAR(64)
    REFERENCES evidence_bundles (bundle_id) ON DELETE RESTRICT;
ALTER TABLE policy_decisions ALTER COLUMN run_id DROP NOT NULL;

CREATE INDEX IF NOT EXISTS ix_policy_decisions_plan
    ON policy_decisions (plan_id);
CREATE INDEX IF NOT EXISTS ix_policy_decisions_bundle
    ON policy_decisions (evidence_bundle_id);
