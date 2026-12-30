CREATE TABLE IF NOT EXISTS agent_call_attempts (
    attempt_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64),
    execution_id VARCHAR(64) NOT NULL,
    case_id VARCHAR(64) NOT NULL,
    agent_version_id VARCHAR(64) NOT NULL,
    run_id VARCHAR(64) NOT NULL,
    attempt_number INTEGER NOT NULL,
    cause VARCHAR(16) NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    ended_at TIMESTAMP WITH TIME ZONE,
    failure_code VARCHAR(32),
    http_status INTEGER,
    reached_agent VARCHAR(8),
    detail_code VARCHAR(32),
    detail_field VARCHAR(64),
    PRIMARY KEY (attempt_id),
    CONSTRAINT uq_agent_call_attempts_number UNIQUE (execution_id, agent_version_id, case_id, attempt_number),
    CONSTRAINT ck_agent_call_attempts_number CHECK (attempt_number >= 1),
    CONSTRAINT ck_agent_call_attempts_cause CHECK (cause IN ('FIRST', 'HTTP', 'JOB', 'RECLAIM', 'PERSON')),
    CONSTRAINT ck_agent_call_attempts_times CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT ck_agent_call_attempts_open CHECK (ended_at IS NOT NULL OR (failure_code IS NULL AND http_status IS NULL AND reached_agent IS NULL AND detail_code IS NULL AND detail_field IS NULL)),
    CONSTRAINT ck_agent_call_attempts_failure_code CHECK (failure_code IS NULL OR failure_code IN ('CONNECTION_FAILED', 'CONNECTION_LOST', 'AUTH_REJECTED', 'ENDPOINT_NOT_FOUND', 'RATE_LIMITED', 'SERVICE_UNAVAILABLE', 'SERVER_ERROR', 'REQUEST_REJECTED', 'PLATFORM_TIMEOUT', 'INVALID_RESPONSE', 'UNKNOWN', 'WORKER_LOST')),
    CONSTRAINT ck_agent_call_attempts_http_status CHECK (http_status IS NULL OR (http_status >= 100 AND http_status <= 999)),
    CONSTRAINT ck_agent_call_attempts_reached_agent CHECK (reached_agent IS NULL OR reached_agent IN ('NO', 'MAYBE', 'YES')),
    CONSTRAINT ck_agent_call_attempts_detail_code CHECK (detail_code IS NULL OR detail_code IN ('EMPTY_BODY', 'NOT_UTF8', 'NOT_JSON', 'NOT_AN_OBJECT', 'WRONG_TYPE', 'EMPTY_VALUE', 'MISSING_FIELD', 'OUT_OF_RANGE', 'UNKNOWN_VALUE', 'CONFLICTING_FIELDS', 'STEP_REFUSED')),
    CONSTRAINT ck_agent_call_attempts_detail CHECK ((detail_code IS NULL OR failure_code IS NOT NULL) AND (detail_field IS NULL OR detail_code IS NOT NULL)),
    FOREIGN KEY (tenant_id) REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    FOREIGN KEY (execution_id) REFERENCES plan_executions (execution_id) ON DELETE RESTRICT,
    FOREIGN KEY (case_id) REFERENCES evaluation_cases (case_id) ON DELETE RESTRICT,
    FOREIGN KEY (agent_version_id) REFERENCES agent_versions (agent_version_id) ON DELETE RESTRICT,
    FOREIGN KEY (run_id) REFERENCES runs (run_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS ix_agent_call_attempts_tenant_id
    ON agent_call_attempts (tenant_id);

CREATE INDEX IF NOT EXISTS ix_agent_call_attempts_run_id
    ON agent_call_attempts (run_id);

CREATE OR REPLACE FUNCTION agent_call_attempts_close_once()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'a row of % is never deleted', TG_TABLE_NAME;
    END IF;

    IF OLD.ended_at IS NOT NULL THEN
        RAISE EXCEPTION 'this row of % is already closed', TG_TABLE_NAME;
    END IF;

    IF NEW.ended_at IS NULL
        OR (NEW.attempt_id, NEW.tenant_id, NEW.execution_id, NEW.case_id, NEW.agent_version_id, NEW.run_id, NEW.attempt_number, NEW.cause, NEW.started_at)
        IS DISTINCT FROM
        (OLD.attempt_id, OLD.tenant_id, OLD.execution_id, OLD.case_id, OLD.agent_version_id, OLD.run_id, OLD.attempt_number, OLD.cause, OLD.started_at)
    THEN
        RAISE EXCEPTION 'an open row of % can only be closed', TG_TABLE_NAME;
    END IF;

    RETURN NEW;
END;
$body$;

DROP TRIGGER IF EXISTS trg_agent_call_attempts_close_once ON agent_call_attempts;
CREATE TRIGGER trg_agent_call_attempts_close_once
    BEFORE UPDATE OR DELETE ON agent_call_attempts
    FOR EACH ROW
    EXECUTE FUNCTION agent_call_attempts_close_once();

DROP TRIGGER IF EXISTS trg_agent_call_attempts_run_tenant_parent ON agent_call_attempts;
CREATE TRIGGER trg_agent_call_attempts_run_tenant_parent
    BEFORE INSERT ON agent_call_attempts
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'runs', 'run_id', 'run_id'
    );

DROP TRIGGER IF EXISTS trg_agent_call_attempts_execution_tenant_parent ON agent_call_attempts;
CREATE TRIGGER trg_agent_call_attempts_execution_tenant_parent
    BEFORE INSERT ON agent_call_attempts
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'plan_executions', 'execution_id', 'execution_id'
    );

DROP TRIGGER IF EXISTS trg_agent_call_attempts_version_tenant_parent ON agent_call_attempts;
CREATE TRIGGER trg_agent_call_attempts_version_tenant_parent
    BEFORE INSERT ON agent_call_attempts
    FOR EACH ROW WHEN (NEW.tenant_id IS NOT NULL)
    EXECUTE FUNCTION enforce_tenant_parent(
        'agent_versions', 'agent_version_id', 'agent_version_id'
    );

ALTER TABLE coverage_gap_occurrences
    DROP CONSTRAINT IF EXISTS ck_coverage_gap_occurrences_kind;

ALTER TABLE coverage_gap_occurrences
    ADD CONSTRAINT ck_coverage_gap_occurrences_kind
    CHECK (kind IN ('EVENT_REFUSED', 'EVENT_UNREGISTERED', 'FIELD_MISSING', 'NOT_OBSERVABLE', 'RUN_INCOMPLETE', 'EVALUATION_REFUSED', 'RUN_CONTRADICTORY', 'UNEXPLAINED_FAILURE', 'TOOL_UNDECLARED', 'TOTALS_MISMATCH', 'AGENT_CALL_FAILED'));

ALTER TABLE coverage_gap_resolutions
    DROP CONSTRAINT IF EXISTS ck_coverage_gap_resolutions_kind;

ALTER TABLE coverage_gap_resolutions
    ADD CONSTRAINT ck_coverage_gap_resolutions_kind
    CHECK (kind IN ('EVENT_REFUSED', 'EVENT_UNREGISTERED', 'FIELD_MISSING', 'NOT_OBSERVABLE', 'RUN_INCOMPLETE', 'EVALUATION_REFUSED', 'RUN_CONTRADICTORY', 'UNEXPLAINED_FAILURE', 'TOOL_UNDECLARED', 'TOTALS_MISMATCH', 'AGENT_CALL_FAILED'));
