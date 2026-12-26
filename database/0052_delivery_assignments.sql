ALTER TABLE delivery_partners
    ADD COLUMN IF NOT EXISTS location_version BIGINT NOT NULL DEFAULT 0 CHECK (location_version >= 0);

CREATE TABLE IF NOT EXISTS delivery_assignments (
    order_id BIGINT PRIMARY KEY REFERENCES orders(id),
    partner_id BIGINT NOT NULL REFERENCES delivery_partners(id),
    assigned_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    completed_at TIMESTAMPTZ,
    CHECK (completed_at IS NULL OR completed_at >= assigned_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS delivery_assignments_active_partner_idx
    ON delivery_assignments (partner_id) WHERE completed_at IS NULL;
