CREATE TABLE IF NOT EXISTS api_idempotency (
    customer_id BIGINT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    operation TEXT NOT NULL CHECK (operation IN ('place_order', 'checkout')),
    idempotency_key TEXT COLLATE "C" NOT NULL
        CHECK (idempotency_key ~ '^[A-Za-z0-9._~-]{1,128}$'),
    request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
    response_body JSONB,
    response_status INTEGER CHECK (response_status = 201),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (customer_id, operation, idempotency_key),
    CHECK ((response_body IS NULL) = (response_status IS NULL))
);
