CREATE TABLE IF NOT EXISTS user_accounts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email VARCHAR(254) NOT NULL UNIQUE CHECK (email = lower(email)),
    password_hash TEXT NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
    role TEXT NOT NULL CHECK (role IN ('CUSTOMER', 'RESTAURANT', 'DELIVERY_PARTNER', 'ADMIN')),
    customer_id BIGINT UNIQUE REFERENCES customers(id) ON DELETE CASCADE,
    restaurant_id BIGINT UNIQUE REFERENCES restaurants(id) ON DELETE CASCADE,
    delivery_partner_id BIGINT UNIQUE REFERENCES delivery_partners(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK (
        (customer_id IS NOT NULL) = (role = 'CUSTOMER')
        AND (restaurant_id IS NOT NULL) = (role = 'RESTAURANT')
        AND (delivery_partner_id IS NOT NULL) = (role = 'DELIVERY_PARTNER')
    )
);
