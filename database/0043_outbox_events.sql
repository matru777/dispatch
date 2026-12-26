CREATE TABLE IF NOT EXISTS outbox_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id UUID NOT NULL UNIQUE,
    order_id BIGINT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('ORDER_PLACED', 'ORDER_STATUS_CHANGED')),
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    published_at TIMESTAMPTZ,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_retry_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS outbox_events_pending_retry_idx
    ON outbox_events (next_retry_at, id)
    WHERE published_at IS NULL;

CREATE INDEX IF NOT EXISTS outbox_events_pending_order_idx
    ON outbox_events (order_id, id)
    WHERE published_at IS NULL;
