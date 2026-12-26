CREATE TABLE IF NOT EXISTS delivery_assignment_jobs (
    order_id BIGINT PRIMARY KEY REFERENCES orders(id),
    state TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (state IN ('PENDING', 'PROCESSING', 'COMPLETED', 'SKIPPED')),
    attempts BIGINT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    claim_token UUID,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at TIMESTAMPTZ,
    CHECK ((state = 'PROCESSING') = (claim_token IS NOT NULL)),
    CHECK ((state IN ('COMPLETED', 'SKIPPED')) = (finished_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS delivery_assignment_jobs_due_idx
    ON delivery_assignment_jobs (next_attempt_at, order_id)
    WHERE state IN ('PENDING', 'PROCESSING');
