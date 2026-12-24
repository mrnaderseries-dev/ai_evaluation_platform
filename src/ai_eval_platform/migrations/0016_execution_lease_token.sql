-- 0016_execution_lease_token.sql: a fencing token for execution attempts.
--
-- ``lease_owner`` and ``lease_expires_at`` say who claims an attempt and for
-- how long. They do not stop a stale worker whose claim was taken over (or
-- whose lease lapsed and was reclaimed) from writing results into an attempt
-- it no longer owns. Every claim or takeover increments this monotonically
-- increasing token; every fenced write compares the token it holds with the
-- persisted one, so a superseded attempt is rejected instead of silently
-- mixing two writers behind one decision.
--
-- Existing rows start at 0, matching a pre-lease or never-claimed row.

ALTER TABLE plan_executions
    ADD COLUMN IF NOT EXISTS lease_token INTEGER NOT NULL DEFAULT 0;
