-- Phase 8: per-component orchestration state.
--
-- The completion barrier already distinguished component kinds and statuses.
-- Signal-driven orchestration needs three more facts per component, all kept on
-- the *same* row so there is one source of truth:
--
--   1. what the component produced (``output_signal_ids``,
--      ``evidence_references``) instead of only the last writer's result_ref;
--   2. how many attempts reached a terminal state (``attempt_count``) and which
--      inputs were consumed (``input_fingerprint``), so a retry is
--      distinguishable from a fresh run;
--   3. a stable error *category* separate from the human-readable message.
--
-- The status vocabulary also gains two states that must not be collapsed:
--
--   * ``succeeded_no_findings`` — the component ran and legitimately produced
--     nothing (an empty detector result); it satisfies a required component.
--   * ``blocked`` — the component could not run because a dependency did not
--     succeed; it never satisfies a required component.
--
-- Repeatability: ADD COLUMN IF NOT EXISTS, DROP CONSTRAINT IF EXISTS followed
-- by ADD CONSTRAINT. Safe to re-apply.
--
-- Additive only: no column is dropped, no row is rewritten, existing rows keep
-- status ``pending``/terminal values which remain inside the new vocabulary.

ALTER TABLE evaluation_component_states
    ADD COLUMN IF NOT EXISTS output_signal_ids JSON NOT NULL DEFAULT '[]';

ALTER TABLE evaluation_component_states
    ADD COLUMN IF NOT EXISTS evidence_references JSON NOT NULL DEFAULT '[]';

ALTER TABLE evaluation_component_states
    ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0;

ALTER TABLE evaluation_component_states
    ADD COLUMN IF NOT EXISTS input_fingerprint VARCHAR(64);

ALTER TABLE evaluation_component_states
    ADD COLUMN IF NOT EXISTS error_category VARCHAR(64);

ALTER TABLE evaluation_component_states
    DROP CONSTRAINT IF EXISTS ck_component_state_status;

ALTER TABLE evaluation_component_states
    ADD CONSTRAINT ck_component_state_status
    CHECK (status IN ('pending', 'running', 'succeeded',
                      'succeeded_no_findings', 'failed', 'skipped',
                      'blocked', 'missing'));
