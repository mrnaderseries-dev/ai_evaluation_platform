-- 0013_identity_tenancy_foundation.sql: humans, tenants and memberships.
--
-- This migration is additive. It creates the identity tables and the audit and
-- attestation records, and it does not touch a single existing row: no tenant
-- column, no backfill and no default tenant. Ownership of pre-existing records
-- is a later, explicitly approved stage.
--
-- Why membership is a table rather than a claim: the identity provider says who
-- a person is, never what they may reach. A login creates a local user and an
-- external identity binding; a tenant role exists only because a membership row
-- grants it.
--
-- ``security_audit_events`` is append-only. The trigger below refuses UPDATE and
-- DELETE for every role the application connects as, so "the audit log cannot
-- be edited" is a property of the database rather than a promise about code.
--
-- Email appears on ``oidc_identities`` and ``invitations``. It is an attribute
-- and a delivery address, never a key: identities are keyed by (issuer,
-- subject), and a user is never looked up by email.

CREATE TABLE IF NOT EXISTS tenants (
    tenant_id VARCHAR(64) PRIMARY KEY,
    slug VARCHAR(64) NOT NULL,
    name VARCHAR(255) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_tenants_status CHECK (status IN ('active', 'suspended', 'archived')),
    CONSTRAINT ck_tenants_slug_length CHECK (length(slug) >= 2)
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_tenants_slug ON tenants (slug);

CREATE TABLE IF NOT EXISTS users (
    user_id VARCHAR(64) PRIMARY KEY,
    display_name VARCHAR(255),
    status VARCHAR(32) NOT NULL DEFAULT 'active',
    last_seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_users_status CHECK (status IN ('active', 'suspended', 'disabled'))
);

CREATE TABLE IF NOT EXISTS oidc_identities (
    identity_id VARCHAR(64) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    issuer VARCHAR(512) NOT NULL,
    subject VARCHAR(255) NOT NULL,
    email VARCHAR(320),
    email_verified BOOLEAN NOT NULL DEFAULT false,
    display_name VARCHAR(255),
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_oidc_identity_subject UNIQUE (issuer, subject)
);

CREATE INDEX IF NOT EXISTS ix_oidc_identities_user_id ON oidc_identities (user_id);

CREATE TABLE IF NOT EXISTS memberships (
    membership_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL REFERENCES tenants (tenant_id) ON DELETE CASCADE,
    user_id VARCHAR(64) NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    role VARCHAR(16) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_membership_tenant_user UNIQUE (tenant_id, user_id),
    CONSTRAINT ck_memberships_role CHECK (role IN ('owner', 'admin', 'editor', 'viewer')),
    CONSTRAINT ck_memberships_status CHECK (status IN ('invited', 'active', 'suspended', 'revoked'))
);

CREATE INDEX IF NOT EXISTS ix_memberships_tenant_id ON memberships (tenant_id);
CREATE INDEX IF NOT EXISTS ix_memberships_user_id ON memberships (user_id);
CREATE INDEX IF NOT EXISTS ix_memberships_tenant_role_status
    ON memberships (tenant_id, role, status);

CREATE TABLE IF NOT EXISTS sessions (
    session_id VARCHAR(64) PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    identity_id VARCHAR(64) REFERENCES oidc_identities (identity_id) ON DELETE SET NULL,
    token_hash VARCHAR(64) NOT NULL,
    issued_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    last_seen_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_sessions_token_hash UNIQUE (token_hash)
);

CREATE INDEX IF NOT EXISTS ix_sessions_user_id ON sessions (user_id);
CREATE INDEX IF NOT EXISTS ix_sessions_user_expires ON sessions (user_id, expires_at);

CREATE TABLE IF NOT EXISTS invitations (
    invitation_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL REFERENCES tenants (tenant_id) ON DELETE CASCADE,
    email VARCHAR(320) NOT NULL,
    role VARCHAR(16) NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    invited_by_user_id VARCHAR(64) REFERENCES users (user_id) ON DELETE SET NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    accepted_at TIMESTAMPTZ,
    accepted_by_user_id VARCHAR(64) REFERENCES users (user_id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_invitations_token_hash UNIQUE (token_hash),
    CONSTRAINT ck_invitations_role CHECK (role IN ('owner', 'admin', 'editor', 'viewer'))
);

CREATE INDEX IF NOT EXISTS ix_invitations_tenant_id ON invitations (tenant_id);
CREATE INDEX IF NOT EXISTS ix_invitations_tenant_email ON invitations (tenant_id, email);

CREATE TABLE IF NOT EXISTS oidc_login_attempts (
    attempt_id VARCHAR(64) PRIMARY KEY,
    state_hash VARCHAR(64) NOT NULL,
    nonce VARCHAR(128) NOT NULL,
    code_verifier VARCHAR(128) NOT NULL,
    redirect_uri VARCHAR(1024) NOT NULL,
    return_path VARCHAR(1024),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CONSTRAINT uq_oidc_login_attempt_state UNIQUE (state_hash)
);

CREATE TABLE IF NOT EXISTS security_audit_events (
    audit_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(64) REFERENCES tenants (tenant_id) ON DELETE SET NULL,
    actor_type VARCHAR(16) NOT NULL,
    actor_id VARCHAR(64),
    actor_label VARCHAR(255),
    action VARCHAR(64) NOT NULL,
    target_type VARCHAR(32),
    target_id VARCHAR(64),
    outcome VARCHAR(16) NOT NULL,
    detail JSON NOT NULL DEFAULT '{}',
    correlation_id VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_security_audit_actor_type
        CHECK (actor_type IN ('user', 'system', 'anonymous')),
    CONSTRAINT ck_security_audit_outcome
        CHECK (outcome IN ('success', 'denied', 'failure'))
);

CREATE INDEX IF NOT EXISTS ix_security_audit_events_tenant_id
    ON security_audit_events (tenant_id);
CREATE INDEX IF NOT EXISTS ix_security_audit_tenant_created
    ON security_audit_events (tenant_id, created_at);
CREATE INDEX IF NOT EXISTS ix_security_audit_action_created
    ON security_audit_events (action, created_at);

CREATE OR REPLACE FUNCTION security_audit_events_append_only()
RETURNS trigger
LANGUAGE plpgsql
AS $body$
BEGIN
    RAISE EXCEPTION 'security_audit_events is append-only';
END;
$body$;

DROP TRIGGER IF EXISTS trg_security_audit_no_mutation ON security_audit_events;

CREATE TRIGGER trg_security_audit_no_mutation
    BEFORE UPDATE OR DELETE ON security_audit_events
    FOR EACH ROW
    EXECUTE FUNCTION security_audit_events_append_only();

CREATE TABLE IF NOT EXISTS ownership_attestations (
    attestation_id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL REFERENCES tenants (tenant_id) ON DELETE RESTRICT,
    entity_type VARCHAR(64) NOT NULL,
    entity_id VARCHAR(64) NOT NULL,
    approved_by VARCHAR(255) NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL,
    evidence_reference VARCHAR(1024) NOT NULL,
    note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_ownership_attestation_entity UNIQUE (entity_type, entity_id)
);

CREATE INDEX IF NOT EXISTS ix_ownership_attestations_tenant_id
    ON ownership_attestations (tenant_id);
