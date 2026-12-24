-- 0015_unique_release_decision.sql: one decision per bundle and policy version.
--
-- Release decisions are idempotent at the persistence boundary, not only by a
-- read-before-insert in the service. Two concurrent decide() calls can both
-- observe no row; without this index they could both insert and queue two
-- publications for the same evidence and policy.
--
-- The index is partial because decisions that predate evidence bundles keep a
-- NULL evidence_bundle_id and are not part of this identity.

CREATE UNIQUE INDEX IF NOT EXISTS uq_policy_decision_bundle_version
    ON policy_decisions (evidence_bundle_id, policy_version_id)
    WHERE evidence_bundle_id IS NOT NULL;
