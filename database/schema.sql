CREATE TABLE IF NOT EXISTS restaurants (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name VARCHAR(150) NOT NULL,
    cuisine VARCHAR(100) NOT NULL,
    is_open BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS menu_items (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    restaurant_id BIGINT NOT NULL
        REFERENCES restaurants(id),
    name VARCHAR(150) NOT NULL,
    price_paise INTEGER NOT NULL
        CHECK (price_paise >= 0),
    is_available BOOLEAN NOT NULL DEFAULT TRUE
);

ALTER TABLE menu_items
    ADD COLUMN IF NOT EXISTS stock INTEGER NOT NULL DEFAULT 20 CHECK (stock >= 0);

CREATE TABLE IF NOT EXISTS customers (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name VARCHAR(150) NOT NULL,
    email VARCHAR(254) NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS orders (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    restaurant_id BIGINT NOT NULL REFERENCES restaurants(id),
    status TEXT NOT NULL DEFAULT 'PLACED',
    total_price_paise BIGINT NOT NULL CHECK (total_price_paise >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS order_items (
    order_id BIGINT NOT NULL REFERENCES orders(id),
    menu_item_id BIGINT NOT NULL REFERENCES menu_items(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_paise INTEGER NOT NULL CHECK (unit_price_paise >= 0),
    PRIMARY KEY (order_id, menu_item_id)
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'orders'::regclass
          AND conname = 'orders_lifecycle_status_check'
    ) THEN
        ALTER TABLE orders
            DROP CONSTRAINT IF EXISTS orders_status_check,
            ADD CONSTRAINT orders_lifecycle_status_check CHECK (status IN (
                'PLACED', 'ACCEPTED', 'PREPARING', 'READY', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'
            ));
    END IF;
END;
$$;

CREATE TABLE IF NOT EXISTS order_status_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    status TEXT NOT NULL CHECK (status IN (
        'PLACED', 'ACCEPTED', 'PREPARING', 'READY', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED'
    )),
    changed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (order_id, status)
);

INSERT INTO order_status_history (order_id, status, changed_at)
SELECT orders.id, 'PLACED', orders.created_at
FROM orders
WHERE NOT EXISTS (
    SELECT 1
    FROM order_status_history
    WHERE order_id = orders.id
      AND status = 'PLACED'
);

CREATE TABLE IF NOT EXISTS carts (
    customer_id BIGINT PRIMARY KEY REFERENCES customers(id),
    restaurant_id BIGINT REFERENCES restaurants(id)
);

CREATE TABLE IF NOT EXISTS cart_items (
    customer_id BIGINT NOT NULL REFERENCES carts(customer_id),
    menu_item_id BIGINT NOT NULL REFERENCES menu_items(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (customer_id, menu_item_id)
);

CREATE TABLE IF NOT EXISTS payments (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    order_id BIGINT UNIQUE REFERENCES orders(id),
    amount_paise BIGINT NOT NULL CHECK (amount_paise >= 0),
    status TEXT NOT NULL CHECK (status IN ('SUCCEEDED', 'DECLINED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK ((status = 'SUCCEEDED') = (order_id IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS payment_refunds (
    payment_id BIGINT PRIMARY KEY REFERENCES payments(id),
    amount_paise BIGINT NOT NULL CHECK (amount_paise >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
