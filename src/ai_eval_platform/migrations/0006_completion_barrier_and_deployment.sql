-- Phase 3/4: the expected-evaluation matrix, its component states, and the
-- deployment registry / authorization / rollout tables.
--
-- Like 0001-0005 this is a *patch* over the schema produced by
-- `Base.metadata.create_all()`; no migration in this repository creates the
-- base tables. It has NOT been executed against a live PostgreSQL server in
-- this environment (no DATABASE_URL).

CREATE TABLE IF NOT EXISTS expected_evaluation_matrices (
    matrix_id             VARCHAR(64) PRIMARY KEY,
    plan_id               VARCHAR(128) NOT NULL
        REFERENCES evaluation_plans (plan_id) ON DELETE CASCADE,
    execution_id          VARCHAR(64) NOT NULL
        REFERENCES plan_executions (execution_id) ON DELETE CASCADE,
    candidate_version_id  VARCHAR(64) NOT NULL,
    baseline_version_id   VARCHAR(64),
    policy_version        VARCHAR(100) NOT NULL,
    components            JSON NOT NULL DEFAULT '[]',
    content_hash          VARCHAR(64) NOT NULL,
    created_at            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_expected_evaluation_matrices_plan_id
    ON expected_evaluation_matrices (plan_id);
CREATE INDEX IF NOT EXISTS ix_expected_evaluation_matrices_execution_id
    ON expected_evaluation_matrices (execution_id);
CREATE INDEX IF NOT EXISTS ix_expected_matrices_plan
    ON expected_evaluation_matrices (plan_id, created_at);
CREATE INDEX IF NOT EXISTS ix_expected_matrices_execution
    ON expected_evaluation_matrices (execution_id);

CREATE TABLE IF NOT EXISTS evaluation_component_states (
    component_state_id  VARCHAR(64) PRIMARY KEY,
    matrix_id           VARCHAR(64) NOT NULL
        REFERENCES expected_evaluation_matrices (matrix_id) ON DELETE CASCADE,
    component_id        VARCHAR(255) NOT NULL,
    component_kind      VARCHAR(32) NOT NULL,
    required            BOOLEAN NOT NULL DEFAULT TRUE,
    status              VARCHAR(32) NOT NULL DEFAULT 'pending',
    result_ref          VARCHAR(255),
    metric_names        JSON NOT NULL DEFAULT '[]',
    evidence_hash       VARCHAR(64),
    started_at          TIMESTAMP WITH TIME ZONE,
    completed_at        TIMESTAMP WITH TIME ZONE,
    error_type          VARCHAR(255),
    error_message       TEXT,
    created_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    CONSTRAINT uq_component_state_per_matrix
        UNIQUE (matrix_id, component_id),
    CONSTRAINT ck_component_state_status
        CHECK (status IN ('pending', 'running', 'succeeded', 'failed',
                          'skipped', 'missing'))
);

CREATE INDEX IF NOT EXISTS ix_evaluation_component_states_matrix_id
    ON evaluation_component_states (matrix_id);
CREATE INDEX IF NOT EXISTS ix_component_states_matrix
    ON evaluation_component_states (matrix_id);

CREATE TABLE IF NOT EXISTS deployment_artifacts (
    artifact_id       VARCHAR(64) PRIMARY KEY,
    agent_version_id  VARCHAR(64) NOT NULL UNIQUE
        REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT,
    content_hash      VARCHAR(64) NOT NULL,
    payload           JSON NOT NULL DEFAULT '{}',
    created_at        TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at        TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_deployment_artifacts_agent_version_id
    ON deployment_artifacts (agent_version_id);

CREATE TABLE IF NOT EXISTS deployment_environments (
    environment_id      VARCHAR(64) PRIMARY KEY,
    name                VARCHAR(255) NOT NULL UNIQUE,
    current_artifact_id VARCHAR(64)
        REFERENCES deployment_artifacts (artifact_id) ON DELETE RESTRICT,
    created_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    updated_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS deployment_authorizations (
    authorization_id     VARCHAR(64) PRIMARY KEY,
    policy_decision_id   VARCHAR(64) NOT NULL
        REFERENCES policy_decisions (policy_decision_id) ON DELETE RESTRICT,
    plan_id              VARCHAR(128),
    evidence_bundle_id   VARCHAR(64)
        REFERENCES evidence_bundles (bundle_id) ON DELETE RESTRICT,
    policy_content_hash  VARCHAR(64) NOT NULL,
    artifact_id          VARCHAR(64) NOT NULL
        REFERENCES deployment_artifacts (artifact_id) ON DELETE RESTRICT,
    environment_id       VARCHAR(64) NOT NULL
        REFERENCES deployment_environments (environment_id) ON DELETE RESTRICT,
    created_at           TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    CONSTRAINT uq_authorization_decision_environment
        UNIQUE (policy_decision_id, environment_id)
);

CREATE INDEX IF NOT EXISTS ix_deployment_authorizations_policy_decision_id
    ON deployment_authorizations (policy_decision_id);
CREATE INDEX IF NOT EXISTS ix_deployment_authorizations_plan_id
    ON deployment_authorizations (plan_id);

CREATE TABLE IF NOT EXISTS deployments (
    deployment_id        VARCHAR(64) PRIMARY KEY,
    authorization_id     VARCHAR(64) NOT NULL
        REFERENCES deployment_authorizations (authorization_id) ON DELETE RESTRICT,
    environment_id       VARCHAR(64) NOT NULL
        REFERENCES deployment_environments (environment_id) ON DELETE RESTRICT,
    artifact_id          VARCHAR(64) NOT NULL
        REFERENCES deployment_artifacts (artifact_id) ON DELETE RESTRICT,
    previous_artifact_id VARCHAR(64)
        REFERENCES deployment_artifacts (artifact_id) ON DELETE SET NULL,
    strategy             VARCHAR(32) NOT NULL,
    status               VARCHAR(32) NOT NULL DEFAULT 'pending',
    started_at           TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    completed_at         TIMESTAMP WITH TIME ZONE,
    failure_reason       TEXT,
    CONSTRAINT ck_deployment_status
        CHECK (status IN ('pending', 'in_progress', 'deployed', 'failed',
                          'rolled_back'))
);

CREATE INDEX IF NOT EXISTS ix_deployments_environment_time
    ON deployments (environment_id, started_at);
CREATE INDEX IF NOT EXISTS ix_deployments_authorization
    ON deployments (authorization_id);

CREATE TABLE IF NOT EXISTS deployment_steps (
    step_id        VARCHAR(64) PRIMARY KEY,
    deployment_id  VARCHAR(64) NOT NULL
        REFERENCES deployments (deployment_id) ON DELETE CASCADE,
    sequence       INTEGER NOT NULL,
    percentage     INTEGER NOT NULL,
    status         VARCHAR(32) NOT NULL,
    health_status  VARCHAR(32) NOT NULL,
    artifact_id    VARCHAR(64) NOT NULL
        REFERENCES deployment_artifacts (artifact_id) ON DELETE RESTRICT,
    detail         TEXT,
    started_at     TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    completed_at   TIMESTAMP WITH TIME ZONE,
    CONSTRAINT uq_deployment_step_sequence UNIQUE (deployment_id, sequence),
    CONSTRAINT ck_deployment_step_percentage
        CHECK (percentage >= 0 AND percentage <= 100)
);

CREATE INDEX IF NOT EXISTS ix_deployment_steps_deployment_id
    ON deployment_steps (deployment_id);
