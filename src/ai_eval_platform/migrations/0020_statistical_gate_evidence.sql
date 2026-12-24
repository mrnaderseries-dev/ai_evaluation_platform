CREATE TABLE IF NOT EXISTS statistical_gate_evidence (
    statistical_gate_evidence_id VARCHAR(64) NOT NULL,
    execution_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    policy_version VARCHAR(100) NOT NULL,
    policy_content_hash VARCHAR(64) NOT NULL,
    method_version VARCHAR(32) NOT NULL,
    candidate_version_id VARCHAR(64) NOT NULL,
    baseline_version_id VARCHAR(64),
    evaluation_run_ids JSON NOT NULL,
    report JSON NOT NULL,
    content_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    PRIMARY KEY (statistical_gate_evidence_id),
    UNIQUE (execution_id),
    FOREIGN KEY (execution_id) REFERENCES plan_executions (execution_id) ON DELETE RESTRICT,
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_statistical_gate_evidence_content_hash
    ON statistical_gate_evidence (content_hash);
CREATE INDEX IF NOT EXISTS ix_statistical_gate_evidence_tenant_id
    ON statistical_gate_evidence (tenant_id);

DROP TRIGGER IF EXISTS trg_statistical_gate_evidence_tenant_parent ON statistical_gate_evidence;
CREATE TRIGGER trg_statistical_gate_evidence_tenant_parent
    BEFORE INSERT OR UPDATE ON statistical_gate_evidence
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'plan_executions', 'execution_id', 'execution_id'
    );
