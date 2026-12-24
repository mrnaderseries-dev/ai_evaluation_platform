CREATE TABLE IF NOT EXISTS case_outcomes (
    case_outcome_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    evidence_bundle_id VARCHAR(64) NOT NULL,
    evaluation_run_id VARCHAR(64) NOT NULL,
    case_id VARCHAR(64) NOT NULL,
    revision INTEGER NOT NULL,
    dataset_version_id VARCHAR(64) NOT NULL,
    case_outcome_version VARCHAR(32) NOT NULL,
    risk VARCHAR(8) NOT NULL,
    outcome VARCHAR(32) NOT NULL,
    outcome_rule VARCHAR(64) NOT NULL,
    reason_codes JSON NOT NULL,
    judge_manifest_hash VARCHAR(64),
    judge_metric_name VARCHAR(100),
    judge_risk_level VARCHAR(8),
    judge_validated BOOLEAN NOT NULL,
    judge_reason_code VARCHAR(64),
    judge_record_id VARCHAR(64),
    judge_record_content_hash VARCHAR(64),
    judge_resolved_at TIMESTAMP WITH TIME ZONE,
    judge_tenant_id VARCHAR(64),
    details JSON NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    computed_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (case_outcome_id),
    CONSTRAINT uq_case_outcomes_bundle_run_case_revision UNIQUE (evidence_bundle_id, evaluation_run_id, case_id, revision),
    CONSTRAINT ck_case_outcomes_revision_positive CHECK (revision >= 1),
    CONSTRAINT ck_case_outcomes_risk CHECK (risk IN ('LOW', 'MEDIUM', 'HIGH')),
    CONSTRAINT ck_case_outcomes_outcome CHECK (outcome IN ('PASS', 'FAIL', 'REVIEW_REQUIRED', 'INCONCLUSIVE')),
    CONSTRAINT ck_case_outcomes_judge_risk_level CHECK (judge_risk_level IS NULL OR judge_risk_level IN ('LOW', 'MEDIUM', 'HIGH')),
    CONSTRAINT ck_case_outcomes_validated_has_record CHECK (judge_validated = FALSE OR (judge_record_id IS NOT NULL AND judge_record_content_hash ~ '^[0-9a-f]{64}$')),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (evidence_bundle_id) REFERENCES evidence_bundles (bundle_id) ON DELETE RESTRICT,
    FOREIGN KEY (evaluation_run_id) REFERENCES evaluation_runs (evaluation_run_id) ON DELETE RESTRICT,
    FOREIGN KEY (case_id) REFERENCES evaluation_cases (case_id) ON DELETE RESTRICT,
    FOREIGN KEY (dataset_version_id) REFERENCES dataset_versions (dataset_version_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_case_outcomes_tenant_id
    ON case_outcomes (tenant_id);

CREATE INDEX IF NOT EXISTS ix_case_outcomes_evidence_bundle_id
    ON case_outcomes (evidence_bundle_id);

CREATE INDEX IF NOT EXISTS ix_case_outcomes_run_case
    ON case_outcomes (evaluation_run_id, case_id);

CREATE INDEX IF NOT EXISTS ix_case_outcomes_content_hash
    ON case_outcomes (content_hash);

CREATE OR REPLACE FUNCTION case_outcomes_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    RAISE EXCEPTION 'case_outcomes is append-only';
END;
$body$;

DROP TRIGGER IF EXISTS trg_case_outcomes_no_mutation ON case_outcomes;
CREATE TRIGGER trg_case_outcomes_no_mutation
    BEFORE UPDATE OR DELETE ON case_outcomes
    FOR EACH ROW
    EXECUTE FUNCTION case_outcomes_append_only();

DROP TRIGGER IF EXISTS trg_case_outcomes_tenant_parent ON case_outcomes;
CREATE TRIGGER trg_case_outcomes_tenant_parent
    BEFORE INSERT OR UPDATE ON case_outcomes
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evidence_bundles', 'bundle_id', 'evidence_bundle_id'
    );

DROP TRIGGER IF EXISTS trg_case_outcomes_run_tenant_parent ON case_outcomes;
CREATE TRIGGER trg_case_outcomes_run_tenant_parent
    BEFORE INSERT OR UPDATE ON case_outcomes
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_runs', 'evaluation_run_id', 'evaluation_run_id'
    );

DROP TRIGGER IF EXISTS trg_case_outcomes_case_tenant_parent ON case_outcomes;
CREATE TRIGGER trg_case_outcomes_case_tenant_parent
    BEFORE INSERT OR UPDATE ON case_outcomes
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_cases', 'case_id', 'case_id'
    );
