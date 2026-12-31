CREATE TABLE IF NOT EXISTS case_investigations (
    investigation_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    execution_id VARCHAR(64) NOT NULL,
    run_id VARCHAR(64) NOT NULL,
    case_id VARCHAR(64) NOT NULL,
    dataset_version_id VARCHAR(64) NOT NULL,
    failing_version_id VARCHAR(64) NOT NULL,
    other_version_id VARCHAR(64),
    failing_version VARCHAR(8) NOT NULL,
    control_kind VARCHAR(32) NOT NULL,
    control_case_id VARCHAR(64),
    cases_asked INTEGER NOT NULL,
    cases_answered INTEGER NOT NULL,
    failure_code VARCHAR(32),
    stop_reason VARCHAR(32),
    claimed_stop_code VARCHAR(32),
    detail_code VARCHAR(32),
    steps_agree BOOLEAN NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    state VARCHAR(32) NOT NULL,
    not_investigated_reason VARCHAR(64),
    verdict_code VARCHAR(64),
    origin VARCHAR(32),
    lease_owner VARCHAR(255),
    lease_expires_at TIMESTAMP WITH TIME ZONE,
    lease_token INTEGER NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    ended_at TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (investigation_id),
    CONSTRAINT uq_case_investigations_run UNIQUE (run_id),
    CONSTRAINT ck_case_investigations_failing_version CHECK (failing_version IN ('NEW', 'OLD')),
    CONSTRAINT ck_case_investigations_versions CHECK (other_version_id IS NULL OR other_version_id <> failing_version_id),
    CONSTRAINT ck_case_investigations_control_kind CHECK (control_kind IN ('ANSWERED_BEFORE', 'NOT_ASKED_BEFORE', 'NONE')),
    CONSTRAINT ck_case_investigations_control_case CHECK ((control_kind = 'NONE') = (control_case_id IS NULL) AND (control_case_id IS NULL OR control_case_id <> case_id)),
    CONSTRAINT ck_case_investigations_counts CHECK (cases_asked >= 1 AND cases_answered >= 0 AND cases_answered <= cases_asked AND (control_kind = 'ANSWERED_BEFORE') = (cases_answered > 0)),
    CONSTRAINT ck_case_investigations_failure_code CHECK (failure_code IS NULL OR failure_code IN ('CONNECTION_FAILED', 'CONNECTION_LOST', 'AUTH_REJECTED', 'ENDPOINT_NOT_FOUND', 'RATE_LIMITED', 'SERVICE_UNAVAILABLE', 'SERVER_ERROR', 'REQUEST_REJECTED', 'PLATFORM_TIMEOUT', 'INVALID_RESPONSE', 'UNKNOWN')),
    CONSTRAINT ck_case_investigations_stop_reason CHECK (stop_reason IS NULL OR stop_reason IN ('STEP_LIMIT', 'TIMEOUT', 'AGENT_ERROR', 'INVALID_OUTPUT', 'CANCELLED', 'WORKER_LOST')),
    CONSTRAINT ck_case_investigations_claimed_stop_code CHECK (claimed_stop_code IS NULL OR claimed_stop_code IN ('CONTEXT_LIMIT', 'INVALID_STEPS', 'MODEL_UNAVAILABLE', 'TOOL_UNAVAILABLE')),
    CONSTRAINT ck_case_investigations_detail_code CHECK (detail_code IS NULL OR detail_code IN ('EMPTY_BODY', 'NOT_UTF8', 'NOT_JSON', 'NOT_AN_OBJECT', 'WRONG_TYPE', 'EMPTY_VALUE', 'MISSING_FIELD', 'OUT_OF_RANGE', 'UNKNOWN_VALUE', 'CONFLICTING_FIELDS', 'STEP_REFUSED')),
    CONSTRAINT ck_case_investigations_state CHECK (state IN ('WAITING', 'RUNNING', 'FINISHED', 'NOT_INVESTIGATED')),
    CONSTRAINT ck_case_investigations_reason CHECK (not_investigated_reason IS NULL OR not_investigated_reason IN ('ACCESS_OR_ADDRESS', 'RATE_LIMITED', 'CAUSE_NOT_NAMED', 'AGENT_ANSWERED', 'PLATFORM_STOPPED', 'STEP_REFUSED', 'CONTRADICTORY_CODES', 'CODE_WITHOUT_DECISION', 'NOT_PROVEN_HARMLESS_FAILING_VERSION', 'NOT_PROVEN_HARMLESS_OTHER_VERSION', 'UNDECLARED_TOOL_USED', 'CASE_LIMIT_REACHED', 'JOB_LIMIT_REACHED')),
    CONSTRAINT ck_case_investigations_verdict_code CHECK (verdict_code IS NULL OR verdict_code IN ('SUSPECT_ENVIRONMENT', 'SUSPECT_NEW_VERSION', 'SUSPECT_OLD_VERSION', 'SUSPECT_VERSION_NEVER_WORKED', 'SUSPECT_OLD_DEFECT_OR_CASE', 'SUSPECT_UNSTABLE', 'NOT_REPRODUCED', 'UNKNOWN')),
    CONSTRAINT ck_case_investigations_origin CHECK (origin IS NULL OR origin IN ('SAID', 'SAID_WITH_STEPS', 'OBSERVED')),
    CONSTRAINT ck_case_investigations_result CHECK ((state = 'FINISHED') = (verdict_code IS NOT NULL) AND (state = 'FINISHED') = (origin IS NOT NULL) AND (state = 'NOT_INVESTIGATED') = (not_investigated_reason IS NOT NULL)),
    CONSTRAINT ck_case_investigations_lease CHECK ((state = 'RUNNING') = (lease_owner IS NOT NULL) AND (state = 'RUNNING') = (lease_expires_at IS NOT NULL) AND lease_token >= 0),
    CONSTRAINT ck_case_investigations_times CHECK ((state IN ('FINISHED', 'NOT_INVESTIGATED')) = (ended_at IS NOT NULL) AND (state IN ('WAITING', 'NOT_INVESTIGATED') OR started_at IS NOT NULL) AND (state <> 'WAITING' OR started_at IS NULL) AND (ended_at IS NULL OR started_at IS NULL OR ended_at >= started_at)),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (execution_id) REFERENCES plan_executions (execution_id) ON DELETE RESTRICT,
    FOREIGN KEY (run_id) REFERENCES runs (run_id) ON DELETE RESTRICT,
    FOREIGN KEY (case_id) REFERENCES evaluation_cases (case_id) ON DELETE RESTRICT,
    FOREIGN KEY (dataset_version_id) REFERENCES dataset_versions (dataset_version_id) ON DELETE RESTRICT,
    FOREIGN KEY (failing_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT,
    FOREIGN KEY (other_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT,
    FOREIGN KEY (control_case_id) REFERENCES evaluation_cases (case_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_case_investigations_tenant_id
    ON case_investigations (tenant_id);

CREATE INDEX IF NOT EXISTS ix_case_investigations_execution_id
    ON case_investigations (execution_id);

CREATE INDEX IF NOT EXISTS ix_case_investigations_claimable
    ON case_investigations (state, created_at);

CREATE TABLE IF NOT EXISTS investigation_requests (
    request_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    investigation_id VARCHAR(64) NOT NULL,
    experiment VARCHAR(16) NOT NULL,
    request_number INTEGER NOT NULL,
    case_id VARCHAR(64) NOT NULL,
    agent_version_id VARCHAR(64) NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    ended_at TIMESTAMP WITH TIME ZONE,
    outcome VARCHAR(16),
    failure_code VARCHAR(32),
    stop_reason VARCHAR(32),
    claimed_stop_code VARCHAR(32),
    detail_code VARCHAR(32),
    steps_agree BOOLEAN NOT NULL,
    PRIMARY KEY (request_id),
    CONSTRAINT uq_investigation_requests_number UNIQUE (investigation_id, experiment, request_number),
    CONSTRAINT ck_investigation_requests_experiment CHECK (experiment IN ('CONTROL_CASE', 'SAME_CASE', 'OTHER_VERSION')),
    CONSTRAINT ck_investigation_requests_number CHECK (request_number >= 1 AND ((experiment = 'CONTROL_CASE' AND request_number <= 1) OR (experiment = 'SAME_CASE' AND request_number <= 3) OR (experiment = 'OTHER_VERSION' AND request_number <= 2))),
    CONSTRAINT ck_investigation_requests_times CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT ck_investigation_requests_outcome CHECK (outcome IS NULL OR outcome IN ('PASSED', 'FAILED', 'NO_RESULT')),
    CONSTRAINT ck_investigation_requests_failure_code CHECK (failure_code IS NULL OR failure_code IN ('CONNECTION_FAILED', 'CONNECTION_LOST', 'AUTH_REJECTED', 'ENDPOINT_NOT_FOUND', 'RATE_LIMITED', 'SERVICE_UNAVAILABLE', 'SERVER_ERROR', 'REQUEST_REJECTED', 'PLATFORM_TIMEOUT', 'INVALID_RESPONSE', 'UNKNOWN')),
    CONSTRAINT ck_investigation_requests_stop_reason CHECK (stop_reason IS NULL OR stop_reason IN ('STEP_LIMIT', 'TIMEOUT', 'AGENT_ERROR', 'INVALID_OUTPUT', 'CANCELLED', 'WORKER_LOST')),
    CONSTRAINT ck_investigation_requests_claimed_stop_code CHECK (claimed_stop_code IS NULL OR claimed_stop_code IN ('CONTEXT_LIMIT', 'INVALID_STEPS', 'MODEL_UNAVAILABLE', 'TOOL_UNAVAILABLE')),
    CONSTRAINT ck_investigation_requests_detail_code CHECK (detail_code IS NULL OR detail_code IN ('EMPTY_BODY', 'NOT_UTF8', 'NOT_JSON', 'NOT_AN_OBJECT', 'WRONG_TYPE', 'EMPTY_VALUE', 'MISSING_FIELD', 'OUT_OF_RANGE', 'UNKNOWN_VALUE', 'CONFLICTING_FIELDS', 'STEP_REFUSED')),
    CONSTRAINT ck_investigation_requests_closed CHECK ((ended_at IS NULL) = (outcome IS NULL)),
    CONSTRAINT ck_investigation_requests_failed CHECK ((outcome IS NOT NULL AND outcome = 'FAILED') = (failure_code IS NOT NULL OR stop_reason IS NOT NULL OR claimed_stop_code IS NOT NULL)),
    CONSTRAINT ck_investigation_requests_details CHECK ((outcome IS NOT NULL AND outcome = 'FAILED') OR (detail_code IS NULL AND NOT steps_agree)),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (investigation_id) REFERENCES case_investigations (investigation_id) ON DELETE RESTRICT,
    FOREIGN KEY (case_id) REFERENCES evaluation_cases (case_id) ON DELETE RESTRICT,
    FOREIGN KEY (agent_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_investigation_requests_tenant_id
    ON investigation_requests (tenant_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_investigation_requests_open
    ON investigation_requests (investigation_id)
    WHERE ended_at IS NULL;

CREATE OR REPLACE FUNCTION case_investigations_finish_once()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'a row of % is never deleted', TG_TABLE_NAME;
    END IF;

    IF OLD.state IN ('FINISHED', 'NOT_INVESTIGATED') THEN
        RAISE EXCEPTION 'this row of % is already finished', TG_TABLE_NAME;
    END IF;

    IF (NEW.investigation_id, NEW.tenant_id, NEW.execution_id, NEW.run_id, NEW.case_id, NEW.dataset_version_id, NEW.failing_version_id, NEW.other_version_id, NEW.failing_version, NEW.control_kind, NEW.control_case_id, NEW.cases_asked, NEW.cases_answered, NEW.failure_code, NEW.stop_reason, NEW.claimed_stop_code, NEW.detail_code, NEW.steps_agree, NEW.created_at)
        IS DISTINCT FROM
        (OLD.investigation_id, OLD.tenant_id, OLD.execution_id, OLD.run_id, OLD.case_id, OLD.dataset_version_id, OLD.failing_version_id, OLD.other_version_id, OLD.failing_version, OLD.control_kind, OLD.control_case_id, OLD.cases_asked, OLD.cases_answered, OLD.failure_code, OLD.stop_reason, OLD.claimed_stop_code, OLD.detail_code, OLD.steps_agree, OLD.created_at)
        OR (OLD.started_at IS NOT NULL AND NEW.started_at IS DISTINCT FROM OLD.started_at)
    THEN
        RAISE EXCEPTION 'what a row of % is about never changes', TG_TABLE_NAME;
    END IF;

    IF NEW.state = 'WAITING' OR (OLD.state = 'WAITING' AND NEW.state <> 'RUNNING') THEN
        RAISE EXCEPTION 'a row of % cannot go from % to %', TG_TABLE_NAME, OLD.state, NEW.state;
    END IF;

    IF NEW.lease_token < OLD.lease_token
        OR (NEW.state = 'RUNNING' AND NEW.lease_owner IS DISTINCT FROM OLD.lease_owner AND NEW.lease_token = OLD.lease_token)
    THEN
        RAISE EXCEPTION 'a new owner of a row of % needs a new token', TG_TABLE_NAME;
    END IF;

    IF NEW.state <> 'RUNNING' AND EXISTS (
        SELECT 1 FROM investigation_requests
        WHERE investigation_id = NEW.investigation_id AND ended_at IS NULL
    ) THEN
        RAISE EXCEPTION 'a row of % with an open request cannot be finished', TG_TABLE_NAME;
    END IF;

    RETURN NEW;
END;
$body$;

DROP TRIGGER IF EXISTS trg_case_investigations_finish_once ON case_investigations;
CREATE TRIGGER trg_case_investigations_finish_once
    BEFORE UPDATE OR DELETE ON case_investigations
    FOR EACH ROW
    EXECUTE FUNCTION case_investigations_finish_once();

CREATE OR REPLACE FUNCTION investigation_requests_close_once()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'a row of % is never deleted', TG_TABLE_NAME;
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (
            SELECT 1 FROM case_investigations
            WHERE investigation_id = NEW.investigation_id AND state = 'RUNNING'
        ) THEN
            RAISE EXCEPTION 'a row of % needs a running investigation', TG_TABLE_NAME;
        END IF;

        RETURN NEW;
    END IF;

    IF OLD.ended_at IS NOT NULL THEN
        RAISE EXCEPTION 'this row of % is already closed', TG_TABLE_NAME;
    END IF;

    IF NEW.ended_at IS NULL
        OR (NEW.request_id, NEW.tenant_id, NEW.investigation_id, NEW.experiment, NEW.request_number, NEW.case_id, NEW.agent_version_id, NEW.started_at)
        IS DISTINCT FROM
        (OLD.request_id, OLD.tenant_id, OLD.investigation_id, OLD.experiment, OLD.request_number, OLD.case_id, OLD.agent_version_id, OLD.started_at)
    THEN
        RAISE EXCEPTION 'an open row of % can only be closed', TG_TABLE_NAME;
    END IF;

    RETURN NEW;
END;
$body$;

DROP TRIGGER IF EXISTS trg_investigation_requests_close_once ON investigation_requests;
CREATE TRIGGER trg_investigation_requests_close_once
    BEFORE INSERT OR UPDATE OR DELETE ON investigation_requests
    FOR EACH ROW
    EXECUTE FUNCTION investigation_requests_close_once();

DROP TRIGGER IF EXISTS trg_case_investigations_execution_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_execution_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'plan_executions', 'execution_id', 'execution_id'
    );

DROP TRIGGER IF EXISTS trg_case_investigations_run_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_run_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'runs', 'run_id', 'run_id'
    );

DROP TRIGGER IF EXISTS trg_case_investigations_case_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_case_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_cases', 'case_id', 'case_id'
    );

DROP TRIGGER IF EXISTS trg_case_investigations_dataset_version_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_dataset_version_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'dataset_versions', 'dataset_version_id', 'dataset_version_id'
    );

DROP TRIGGER IF EXISTS trg_case_investigations_failing_version_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_failing_version_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'failing_version_id'
    );

DROP TRIGGER IF EXISTS trg_case_investigations_other_version_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_other_version_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'other_version_id'
    );

DROP TRIGGER IF EXISTS trg_case_investigations_control_case_tenant_parent ON case_investigations;
CREATE TRIGGER trg_case_investigations_control_case_tenant_parent
    BEFORE INSERT ON case_investigations
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_cases', 'case_id', 'control_case_id'
    );

DROP TRIGGER IF EXISTS trg_investigation_requests_investigation_tenant_parent ON investigation_requests;
CREATE TRIGGER trg_investigation_requests_investigation_tenant_parent
    BEFORE INSERT ON investigation_requests
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'case_investigations', 'investigation_id', 'investigation_id'
    );

DROP TRIGGER IF EXISTS trg_investigation_requests_case_tenant_parent ON investigation_requests;
CREATE TRIGGER trg_investigation_requests_case_tenant_parent
    BEFORE INSERT ON investigation_requests
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'evaluation_cases', 'case_id', 'case_id'
    );

DROP TRIGGER IF EXISTS trg_investigation_requests_agent_version_tenant_parent ON investigation_requests;
CREATE TRIGGER trg_investigation_requests_agent_version_tenant_parent
    BEFORE INSERT ON investigation_requests
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'agent_version_id'
    );
