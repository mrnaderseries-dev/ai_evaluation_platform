-- 0012_evaluation_job_queue.sql: make plan_executions a durable job queue.
--
-- Before this migration the API created the execution row as ``running`` and
-- executed it in a FastAPI background task of the API process. A 202 was
-- therefore guaranteed only for as long as that process lived, and there was
-- no state a separate worker could discover.
--
-- This migration adds the queue states and the attempt metadata a worker
-- needs. It does not add a second execution model: the lease columns from 0009
-- and ``ReleaseEvaluationService.resume_execution`` keep their meaning.
--
-- States:
--
--   * ``pending``       -- accepted, persisted, not yet started;
--   * ``running``       -- an owner holds (or held) the attempt;
--   * ``retry_pending`` -- an attempt failed and another is scheduled;
--   * ``completed``     -- terminal success;
--   * ``failed``        -- terminal failure, retry budget exhausted.
--
-- ``attempt_count`` counts attempts that actually ran, ``max_attempts`` is the
-- bound (per row, so a deployment can lower it without a code change), and
-- ``available_at`` delays a retry without blocking the queue behind it.
--
-- Existing rows: the new columns have defaults, and ``running`` / ``completed``
-- / ``failed`` remain valid under the widened CHECK, so no row is rewritten.

ALTER TABLE plan_executions
    ALTER COLUMN status SET DEFAULT 'pending';

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS max_attempts INTEGER NOT NULL DEFAULT 3;

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS available_at TIMESTAMPTZ;

ALTER TABLE plan_executions
    DROP CONSTRAINT IF EXISTS ck_plan_execution_status;

ALTER TABLE plan_executions
    ADD CONSTRAINT ck_plan_execution_status
    CHECK (status IN ('pending', 'running', 'retry_pending', 'completed', 'failed'));

CREATE INDEX IF NOT EXISTS ix_plan_executions_claimable
    ON plan_executions (status, available_at);

-- At most one unfinished job per plan. The older
-- "uq_plan_executions_running" index covers only "running", so an
-- accepted-but-not-started job would let a second trigger for the same plan
-- queue a duplicate evaluation. Terminal rows are excluded, so re-evaluating
-- a finished plan remains allowed.
CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_executions_active
    ON plan_executions (plan_id)
    WHERE status IN ('pending', 'retry_pending', 'running');
