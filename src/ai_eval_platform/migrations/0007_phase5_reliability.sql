-- Phase 5: reliability hardening (concurrency invariants + policy pin).
--
-- Adds the database-enforced guarantees the release/deployment path relies on:
--   1. at most one *running* execution per plan;
--   2. at most one active rollout per authorization and per environment;
--   3. a persisted policy content hash on the expectation matrix, written
--      before the executor runs;
--   4. an explicit step-status vocabulary that includes ``applying`` so an
--      interrupted external change is distinguishable from success/failure.
--
-- Repeatability (deliberate):
--   * ALTER TABLE ... ADD COLUMN IF NOT EXISTS  -> repeatable
--   * CREATE INDEX IF NOT EXISTS                -> repeatable
--   * the CHECK constraint is added inside a DO block guarded by
--     pg_constraint, so it is repeatable too.
--
-- Pre-existing data: the two partial UNIQUE indexes fail to build if the
-- database already contains more than one running execution for a plan, or
-- more than one active deployment for an authorization/environment. Resolve
-- those rows first; this migration does not modify data.
--
-- NOT executed in this environment (no DATABASE_URL). See
-- phase5_reliability_report.md.
--
-- Like 0001-0006 this is a patch over `Base.metadata.create_all()`; no
-- migration creates the base tables.

ALTER TABLE expected_evaluation_matrices
    ADD COLUMN IF NOT EXISTS policy_content_hash VARCHAR(64);

CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_executions_running
    ON plan_executions (plan_id)
    WHERE status = 'running';

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_deployment_per_authorization
    ON deployments (authorization_id)
    WHERE status IN ('pending', 'in_progress');

CREATE UNIQUE INDEX IF NOT EXISTS uq_active_deployment_per_environment
    ON deployments (environment_id)
    WHERE status IN ('pending', 'in_progress');

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_deployment_step_status'
          AND conrelid = 'deployment_steps'::regclass
    ) THEN
        ALTER TABLE deployment_steps
            ADD CONSTRAINT ck_deployment_step_status
            CHECK (status IN ('applying', 'healthy', 'unhealthy', 'unknown',
                              'failed', 'restored'));
    END IF;
END
$$;
