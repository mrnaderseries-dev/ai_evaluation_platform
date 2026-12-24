-- 0004_outbox_events.sql: Create outbox_events table for reliable event processing

CREATE TABLE IF NOT EXISTS outbox_events (
    outbox_event_id VARCHAR(64) PRIMARY KEY,
    event_id VARCHAR(64) NOT NULL,
    aggregate_type VARCHAR(100) NOT NULL,
    aggregate_id VARCHAR(64) NOT NULL,
    topic VARCHAR(255) NOT NULL,
    message_key VARCHAR(255) NOT NULL,
    payload JSON NOT NULL DEFAULT '{}',
    status VARCHAR(32) NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    published_at TIMESTAMP WITH TIME ZONE,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS ix_outbox_status_created ON outbox_events (status, created_at);
CREATE INDEX IF NOT EXISTS ix_outbox_aggregate ON outbox_events (aggregate_type, aggregate_id);