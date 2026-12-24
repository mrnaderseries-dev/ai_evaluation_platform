CREATE TABLE IF NOT EXISTS evaluator_manifests (
    manifest_hash VARCHAR(64) NOT NULL,
    metric_name VARCHAR(100) NOT NULL,
    implementation_version VARCHAR(100) NOT NULL,
    payload JSON NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (manifest_hash)
);
CREATE INDEX IF NOT EXISTS ix_evaluator_manifests_metric_name
    ON evaluator_manifests (metric_name);

ALTER TABLE evaluation_runs
    ADD COLUMN IF NOT EXISTS evaluator_set_hash VARCHAR(64);
CREATE INDEX IF NOT EXISTS ix_evaluation_runs_evaluator_set_hash
    ON evaluation_runs (evaluator_set_hash);

ALTER TABLE evaluation_results
    ADD COLUMN IF NOT EXISTS evaluator_manifest_hash VARCHAR(64)
    REFERENCES evaluator_manifests (manifest_hash) ON DELETE RESTRICT;
CREATE INDEX IF NOT EXISTS ix_evaluation_results_evaluator_manifest_hash
    ON evaluation_results (evaluator_manifest_hash);
