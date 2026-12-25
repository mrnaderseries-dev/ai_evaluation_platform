-- 0024_event_producers.sql: who produced each event, kept conflicts, run completeness.
--
-- Event contract v1, sections 2 to 4. Every new column is nullable with no
-- default. Rows written before this migration keep NULL and are read as the
-- legacy producer; nothing is rewritten.
--
-- ``uq_event_run_sequence`` is dropped: two producers may use one number in a
-- run, and one producer using one number for two event_ids is a contradiction
-- that is kept and marked, never refused. The non-unique index serves the
-- per-run, per-producer allocation and the contract order. Allocation takes a
-- row lock on the run, so the platform never gives two of its own events one
-- number.

ALTER TABLE events
    ADD COLUMN IF NOT EXISTS producer_id VARCHAR(128);

ALTER TABLE events
    ADD COLUMN IF NOT EXISTS evidence_basis VARCHAR(16);

ALTER TABLE events
    ADD COLUMN IF NOT EXISTS trace_id VARCHAR(128);

ALTER TABLE events
    ADD COLUMN IF NOT EXISTS session_id VARCHAR(128);

ALTER TABLE events
    DROP CONSTRAINT IF EXISTS ck_events_evidence_basis;

ALTER TABLE events
    ADD CONSTRAINT ck_events_evidence_basis
    CHECK (evidence_basis IS NULL OR evidence_basis IN ('OBSERVED', 'CLAIMED'));

ALTER TABLE events DROP CONSTRAINT IF EXISTS uq_event_run_sequence;

CREATE INDEX IF NOT EXISTS ix_events_run_producer_sequence ON events (run_id, producer_id, sequence_number);

ALTER TABLE runs ADD COLUMN IF NOT EXISTS completeness VARCHAR(16);

ALTER TABLE runs
    DROP CONSTRAINT IF EXISTS ck_runs_completeness;

ALTER TABLE runs
    ADD CONSTRAINT ck_runs_completeness
    CHECK (completeness IS NULL OR completeness IN ('COMPLETE', 'INCOMPLETE', 'CONTRADICTORY', 'UNKNOWN'));
