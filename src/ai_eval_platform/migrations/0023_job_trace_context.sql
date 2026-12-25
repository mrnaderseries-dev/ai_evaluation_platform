-- 0023_job_trace_context.sql: the W3C trace context of the request that queued a job.
--
-- The API and the evaluation worker are separate processes, and the
-- ``plan_executions`` row is their only link. The API stores the
-- ``traceparent`` of the request that created the pending job, and the worker
-- reads it back when it claims the job, so the worker's ``evaluation.job``
-- span continues the request's trace instead of starting a new one.
--
-- Nullable with no default: rows created before this migration, executions
-- created outside the API, and requests without an active span keep NULL, and
-- the worker then starts a new trace. ``tracestate`` is not stored.

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS traceparent VARCHAR(64);
