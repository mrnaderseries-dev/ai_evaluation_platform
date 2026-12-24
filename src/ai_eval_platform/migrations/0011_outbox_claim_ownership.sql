-- 0011_outbox_claim_ownership.sql: owner and lease for outbox claims.
--
-- Before this migration a claim was only ``status = 'claimed'``. Nothing
-- recorded which relay held a row, and ``release_claims`` returned every
-- claimed row to ``pending`` -- including a row another live relay was
-- publishing. Reproduced on PostgreSQL: relay A claimed a row, relay B called
-- ``release_claims``, the row went back to ``pending`` and B's count was 1.
--
-- Two nullable columns make a claim attributable and expirable:
--
--   * ``claim_owner``       -- identity of the process that claimed the row;
--   * ``claim_expires_at``  -- when that claim lapses.
--
-- Semantics:
--
--   * ``claimed`` with a live lease is owned by ``claim_owner``; only that
--     owner may acknowledge it, and no other relay may release it;
--   * ``claimed`` with an expired (or absent) lease is abandoned and may be
--     released or reclaimed by any relay;
--   * releasing clears both columns, so the next claim starts clean.
--
-- Additive only: existing rows keep NULL, which reads as "abandoned", exactly
-- the recovery behaviour a row claimed by the previous code needs.

ALTER TABLE outbox_events
    ADD COLUMN IF NOT EXISTS claim_owner VARCHAR(128);

ALTER TABLE outbox_events
    ADD COLUMN IF NOT EXISTS claim_expires_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS ix_outbox_claim_expiry
    ON outbox_events (status, claim_expires_at);
