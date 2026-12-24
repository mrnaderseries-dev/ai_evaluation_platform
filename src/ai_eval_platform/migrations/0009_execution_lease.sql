-- Phase 9: execution leases (distinguish a live attempt from an abandoned one).
--
-- Before this migration, a worker that died mid-execution left the row in
-- ``running`` forever. ``uq_plan_executions_running`` then refused every new
-- attempt for that plan, and nothing could tell that execution apart from one
-- that is genuinely still in progress: resuming it would have meant racing a
-- live worker, which is exactly what the partial unique index exists to
-- prevent.
--
-- Two nullable columns record who may still be working and until when:
--
--   * ``lease_owner``       — identity of the worker holding the attempt;
--   * ``lease_expires_at``  — when that claim lapses (owned by the worker, so
--                             the algorithm is "the holder decides", not "a
--                             timestamp written once and trusted forever").
--
-- Semantics the application relies on:
--
--   * ``status = 'running'`` AND lease in the future  -> live, must not be taken
--     over ("lease held");
--   * ``status = 'running'`` AND lease expired/NULL   -> abandoned, reclaimable
--     (NULL is the pre-lease state; such a row cannot have a live owner);
--   * terminal (``completed`` / ``failed``)           -> no lease at all.
--
-- Reclaim is a state transition on the *same* row, so
-- ``uq_plan_executions_running`` is still the single concurrency authority: no
-- second ``running`` row is ever created for a plan.
--
-- Repeatability (deliberate): ADD COLUMN IF NOT EXISTS and
-- CREATE INDEX IF NOT EXISTS. Additive only; no row is rewritten and no column
-- is dropped, so existing databases keep working unchanged (their running rows
-- simply become reclaimable, which is the behaviour a stuck row needs).

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS lease_owner VARCHAR(128);

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;

-- The reconciler scans expired running leases; a partial index keeps that scan
-- proportional to the number of live attempts rather than the table size.
CREATE INDEX IF NOT EXISTS ix_plan_executions_expired_lease
    ON plan_executions (lease_expires_at)
    WHERE status = 'running';
