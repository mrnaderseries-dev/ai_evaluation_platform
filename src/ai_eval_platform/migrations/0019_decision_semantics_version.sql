ALTER TABLE policy_decisions
    ADD COLUMN IF NOT EXISTS decision_semantics_version VARCHAR(32) NOT NULL DEFAULT '1.0.0';
