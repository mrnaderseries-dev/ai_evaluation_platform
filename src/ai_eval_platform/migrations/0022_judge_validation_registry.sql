CREATE TABLE IF NOT EXISTS judge_validation_item_sets (
    item_set_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    item_set_content_hash VARCHAR(64) NOT NULL,
    schema_version VARCHAR(64) NOT NULL,
    item_payload JSON NOT NULL,
    source_document_content_hashes JSON NOT NULL,
    dataset_version_id VARCHAR(64),
    item_count INTEGER NOT NULL,
    row_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (item_set_id),
    CONSTRAINT ck_judge_validation_item_sets_item_count CHECK (item_count >= 1),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (dataset_version_id) REFERENCES dataset_versions (dataset_version_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_judge_validation_item_sets_tenant_id
    ON judge_validation_item_sets (tenant_id);

CREATE INDEX IF NOT EXISTS ix_judge_validation_item_sets_content_hash
    ON judge_validation_item_sets (item_set_content_hash);

CREATE TABLE IF NOT EXISTS judge_validation_label_sets (
    label_set_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    item_set_id VARCHAR(64) NOT NULL,
    item_set_content_hash VARCHAR(64) NOT NULL,
    label_content_hash VARCHAR(64) NOT NULL,
    schema_version VARCHAR(64) NOT NULL,
    label_payload JSON NOT NULL,
    label_origin VARCHAR(16) NOT NULL,
    annotator_count INTEGER NOT NULL,
    annotation_isolation_attested BOOLEAN NOT NULL,
    percent_agreement DOUBLE PRECISION NOT NULL,
    cohen_kappa DOUBLE PRECISION,
    cohen_kappa_status VARCHAR(40) NOT NULL,
    disagreement_count INTEGER NOT NULL,
    row_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (label_set_id),
    CONSTRAINT ck_judge_validation_label_sets_human CHECK (label_origin = 'human'),
    CONSTRAINT ck_judge_validation_label_sets_annotators CHECK (annotator_count >= 2),
    CONSTRAINT ck_judge_validation_label_sets_isolation CHECK (annotation_isolation_attested = TRUE),
    CONSTRAINT ck_judge_validation_label_sets_agreement CHECK (percent_agreement >= 0 AND percent_agreement <= 1),
    CONSTRAINT ck_judge_validation_label_sets_kappa CHECK ((cohen_kappa_status = 'DEFINED' AND cohen_kappa IS NOT NULL AND cohen_kappa >= -1 AND cohen_kappa <= 1) OR (cohen_kappa_status = 'UNDEFINED_EXPECTED_AGREEMENT_ONE' AND cohen_kappa IS NULL)),
    CONSTRAINT ck_judge_validation_label_sets_disagreements CHECK (disagreement_count >= 0),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (item_set_id) REFERENCES judge_validation_item_sets (item_set_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_judge_validation_label_sets_tenant_id
    ON judge_validation_label_sets (tenant_id);

CREATE INDEX IF NOT EXISTS ix_judge_validation_label_sets_item_set_id
    ON judge_validation_label_sets (item_set_id);

CREATE INDEX IF NOT EXISTS ix_judge_validation_label_sets_label_content_hash
    ON judge_validation_label_sets (label_content_hash);

CREATE TABLE IF NOT EXISTS judge_validation_studies (
    study_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    item_set_id VARCHAR(64) NOT NULL,
    study_kind VARCHAR(16) NOT NULL,
    manifest_hash VARCHAR(64) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    item_set_content_hash VARCHAR(64) NOT NULL,
    risk_assignment JSON NOT NULL,
    risk_assignment_content_hash VARCHAR(64) NOT NULL,
    planned_answer_count INTEGER NOT NULL,
    confidence_level DOUBLE PRECISION NOT NULL,
    false_accept_limits JSON NOT NULL,
    false_reject_limit DOUBLE PRECISION NOT NULL,
    attempt_ordinal INTEGER NOT NULL,
    earlier_attempt_count INTEGER NOT NULL,
    model_binding_kind VARCHAR(32) NOT NULL,
    model_binding_reference VARCHAR(255) NOT NULL,
    tuning_content_hashes JSON NOT NULL,
    provenance_attestation TEXT NOT NULL,
    registered_by VARCHAR(255) NOT NULL,
    registered_at TIMESTAMP WITH TIME ZONE NOT NULL,
    row_hash VARCHAR(64) NOT NULL,
    PRIMARY KEY (study_id),
    CONSTRAINT uq_judge_validation_studies_item_set_attempt UNIQUE (item_set_id, attempt_ordinal),
    CONSTRAINT ck_judge_validation_studies_kind CHECK (study_kind IN ('PILOT', 'CONFIRMATORY')),
    CONSTRAINT ck_judge_validation_studies_planned CHECK (planned_answer_count >= 1),
    CONSTRAINT ck_judge_validation_studies_confidence CHECK (confidence_level = 0.95),
    CONSTRAINT ck_judge_validation_studies_false_reject_limit CHECK (false_reject_limit = 0.15),
    CONSTRAINT ck_judge_validation_studies_attempts CHECK (attempt_ordinal >= 1 AND earlier_attempt_count = attempt_ordinal - 1),
    CONSTRAINT ck_judge_validation_studies_binding CHECK (model_binding_kind IN ('IMMUTABLE_MODEL_ID', 'PINNED_PROVIDER_REVISION', 'LOCAL_WEIGHTS_DIGEST', 'MUTABLE_ALIAS')),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (item_set_id) REFERENCES judge_validation_item_sets (item_set_id) ON DELETE RESTRICT,
    FOREIGN KEY (manifest_hash) REFERENCES evaluator_manifests (manifest_hash) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_judge_validation_studies_tenant_id
    ON judge_validation_studies (tenant_id);

CREATE INDEX IF NOT EXISTS ix_judge_validation_studies_manifest_hash
    ON judge_validation_studies (manifest_hash);

CREATE TABLE IF NOT EXISTS judge_validation_item_set_exposures (
    exposure_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    study_id VARCHAR(64) NOT NULL,
    item_set_id VARCHAR(64) NOT NULL,
    item_set_content_hash VARCHAR(64) NOT NULL,
    manifest_hash VARCHAR(64) NOT NULL,
    judge_outputs_content_hash VARCHAR(64) NOT NULL,
    unresolved_error_count INTEGER NOT NULL,
    seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
    row_hash VARCHAR(64) NOT NULL,
    PRIMARY KEY (exposure_id),
    CONSTRAINT uq_judge_validation_exposures_study_outputs UNIQUE (study_id, judge_outputs_content_hash),
    CONSTRAINT ck_judge_validation_exposures_errors CHECK (unresolved_error_count >= 0),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (study_id) REFERENCES judge_validation_studies (study_id) ON DELETE RESTRICT,
    FOREIGN KEY (item_set_id) REFERENCES judge_validation_item_sets (item_set_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_judge_validation_item_set_exposures_tenant_id
    ON judge_validation_item_set_exposures (tenant_id);

CREATE INDEX IF NOT EXISTS ix_judge_validation_exposures_item_set_id
    ON judge_validation_item_set_exposures (item_set_id);

CREATE TABLE IF NOT EXISTS judge_validation_records (
    validation_record_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    record_type VARCHAR(16) NOT NULL,
    status VARCHAR(24) NOT NULL,
    prior_record_id VARCHAR(64),
    study_id VARCHAR(64),
    label_set_id VARCHAR(64),
    item_set_id VARCHAR(64) NOT NULL,
    manifest_hash VARCHAR(64) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    risk_level VARCHAR(8) NOT NULL,
    model_binding_kind VARCHAR(32) NOT NULL,
    model_binding_reference VARCHAR(255) NOT NULL,
    item_set_content_hash VARCHAR(64) NOT NULL,
    valid_from TIMESTAMP WITH TIME ZONE NOT NULL,
    valid_until TIMESTAMP WITH TIME ZONE,
    record_payload JSON NOT NULL,
    evidence_payload JSON NOT NULL,
    reason TEXT,
    recorded_by VARCHAR(255) NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    row_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (validation_record_id),
    CONSTRAINT uq_judge_validation_records_prior UNIQUE (prior_record_id),
    CONSTRAINT ck_judge_validation_records_type CHECK (record_type IN ('PILOT', 'VALIDATION', 'CORRECTION', 'REVOCATION')),
    CONSTRAINT ck_judge_validation_records_status CHECK (status IN ('PILOT_REJECTED', 'PILOT_INCONCLUSIVE', 'VALIDATED', 'REJECTED', 'INCONCLUSIVE', 'REVOKED')),
    CONSTRAINT ck_judge_validation_records_type_status CHECK ((record_type = 'REVOCATION') = (status = 'REVOKED') AND NOT (record_type = 'PILOT' AND status NOT IN ('PILOT_REJECTED', 'PILOT_INCONCLUSIVE')) AND NOT (record_type = 'VALIDATION' AND status NOT IN ('VALIDATED', 'REJECTED', 'INCONCLUSIVE'))),
    CONSTRAINT ck_judge_validation_records_revocation_shape CHECK ((record_type = 'REVOCATION') = (study_id IS NULL AND label_set_id IS NULL)),
    CONSTRAINT ck_judge_validation_records_risk_level CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH')),
    CONSTRAINT ck_judge_validation_records_binding CHECK (model_binding_kind IN ('IMMUTABLE_MODEL_ID', 'PINNED_PROVIDER_REVISION', 'LOCAL_WEIGHTS_DIGEST', 'MUTABLE_ALIAS')),
    CONSTRAINT ck_judge_validation_records_validated CHECK (status <> 'VALIDATED' OR (valid_until IS NOT NULL AND valid_until > valid_from AND model_binding_kind <> 'MUTABLE_ALIAS')),
    CONSTRAINT ck_judge_validation_records_unvalidated CHECK (status = 'VALIDATED' OR valid_until IS NULL),
    CONSTRAINT ck_judge_validation_records_validity_window CHECK (valid_until IS NULL OR valid_until <= valid_from + INTERVAL '180 days'),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (prior_record_id) REFERENCES judge_validation_records (validation_record_id) ON DELETE RESTRICT,
    FOREIGN KEY (study_id) REFERENCES judge_validation_studies (study_id) ON DELETE RESTRICT,
    FOREIGN KEY (label_set_id) REFERENCES judge_validation_label_sets (label_set_id) ON DELETE RESTRICT,
    FOREIGN KEY (item_set_id) REFERENCES judge_validation_item_sets (item_set_id) ON DELETE RESTRICT,
    FOREIGN KEY (manifest_hash) REFERENCES evaluator_manifests (manifest_hash) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_judge_validation_records_tenant_id
    ON judge_validation_records (tenant_id);

CREATE INDEX IF NOT EXISTS ix_judge_validation_records_identity
    ON judge_validation_records (tenant_id, manifest_hash, metric_name, risk_level);

CREATE INDEX IF NOT EXISTS ix_judge_validation_records_content_hash
    ON judge_validation_records (content_hash);

CREATE UNIQUE INDEX IF NOT EXISTS ux_judge_validation_records_root
    ON judge_validation_records (COALESCE(tenant_id, ''), manifest_hash, metric_name, risk_level)
    WHERE prior_record_id IS NULL;

CREATE OR REPLACE FUNCTION judge_validation_registry_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END;
$body$;

DROP TRIGGER IF EXISTS trg_judge_validation_item_sets_no_mutation ON judge_validation_item_sets;
CREATE TRIGGER trg_judge_validation_item_sets_no_mutation
    BEFORE UPDATE OR DELETE ON judge_validation_item_sets
    FOR EACH ROW
    EXECUTE FUNCTION judge_validation_registry_append_only();

DROP TRIGGER IF EXISTS trg_judge_validation_label_sets_no_mutation ON judge_validation_label_sets;
CREATE TRIGGER trg_judge_validation_label_sets_no_mutation
    BEFORE UPDATE OR DELETE ON judge_validation_label_sets
    FOR EACH ROW
    EXECUTE FUNCTION judge_validation_registry_append_only();

DROP TRIGGER IF EXISTS trg_judge_validation_studies_no_mutation ON judge_validation_studies;
CREATE TRIGGER trg_judge_validation_studies_no_mutation
    BEFORE UPDATE OR DELETE ON judge_validation_studies
    FOR EACH ROW
    EXECUTE FUNCTION judge_validation_registry_append_only();

DROP TRIGGER IF EXISTS trg_judge_validation_exposures_no_mutation ON judge_validation_item_set_exposures;
CREATE TRIGGER trg_judge_validation_exposures_no_mutation
    BEFORE UPDATE OR DELETE ON judge_validation_item_set_exposures
    FOR EACH ROW
    EXECUTE FUNCTION judge_validation_registry_append_only();

DROP TRIGGER IF EXISTS trg_judge_validation_records_no_mutation ON judge_validation_records;
CREATE TRIGGER trg_judge_validation_records_no_mutation
    BEFORE UPDATE OR DELETE ON judge_validation_records
    FOR EACH ROW
    EXECUTE FUNCTION judge_validation_registry_append_only();

CREATE OR REPLACE FUNCTION judge_validation_records_lineage()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
DECLARE
    prior judge_validation_records%ROWTYPE;
BEGIN
    IF NEW.prior_record_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT * INTO prior FROM judge_validation_records WHERE validation_record_id = NEW.prior_record_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'judge validation record lineage refers to a missing record';
    END IF;
    IF prior.tenant_id IS DISTINCT FROM NEW.tenant_id
        OR prior.manifest_hash <> NEW.manifest_hash
        OR prior.metric_name <> NEW.metric_name
        OR prior.risk_level <> NEW.risk_level THEN
        RAISE EXCEPTION 'judge validation record lineage crosses tenant or identity';
    END IF;
    IF prior.status = 'REVOKED' AND NEW.record_type <> 'VALIDATION' THEN
        RAISE EXCEPTION 'only a fresh validation may follow a revocation';
    END IF;
    RETURN NEW;
END;
$body$;

DROP TRIGGER IF EXISTS trg_judge_validation_records_lineage ON judge_validation_records;
CREATE TRIGGER trg_judge_validation_records_lineage
    BEFORE INSERT ON judge_validation_records
    FOR EACH ROW
    EXECUTE FUNCTION judge_validation_records_lineage();

DROP TRIGGER IF EXISTS trg_judge_validation_label_sets_tenant_parent ON judge_validation_label_sets;
CREATE TRIGGER trg_judge_validation_label_sets_tenant_parent
    BEFORE INSERT OR UPDATE ON judge_validation_label_sets
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'judge_validation_item_sets', 'item_set_id', 'item_set_id'
    );

DROP TRIGGER IF EXISTS trg_judge_validation_studies_tenant_parent ON judge_validation_studies;
CREATE TRIGGER trg_judge_validation_studies_tenant_parent
    BEFORE INSERT OR UPDATE ON judge_validation_studies
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'judge_validation_item_sets', 'item_set_id', 'item_set_id'
    );

DROP TRIGGER IF EXISTS trg_judge_validation_exposures_tenant_parent ON judge_validation_item_set_exposures;
CREATE TRIGGER trg_judge_validation_exposures_tenant_parent
    BEFORE INSERT OR UPDATE ON judge_validation_item_set_exposures
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'judge_validation_studies', 'study_id', 'study_id'
    );

DROP TRIGGER IF EXISTS trg_judge_validation_records_item_set_tenant_parent ON judge_validation_records;
CREATE TRIGGER trg_judge_validation_records_item_set_tenant_parent
    BEFORE INSERT OR UPDATE ON judge_validation_records
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'judge_validation_item_sets', 'item_set_id', 'item_set_id'
    );

DROP TRIGGER IF EXISTS trg_judge_validation_records_study_tenant_parent ON judge_validation_records;
CREATE TRIGGER trg_judge_validation_records_study_tenant_parent
    BEFORE INSERT OR UPDATE ON judge_validation_records
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'judge_validation_studies', 'study_id', 'study_id'
    );

DROP TRIGGER IF EXISTS trg_judge_validation_records_label_tenant_parent ON judge_validation_records;
CREATE TRIGGER trg_judge_validation_records_label_tenant_parent
    BEFORE INSERT OR UPDATE ON judge_validation_records
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'judge_validation_label_sets', 'label_set_id', 'label_set_id'
    );
