CREATE TABLE IF NOT EXISTS delivery_partners (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name VARCHAR(150) NOT NULL CHECK (name ~ '[^[:space:]]'),
    availability TEXT NOT NULL DEFAULT 'OFFLINE'
        CHECK (availability IN ('OFFLINE', 'AVAILABLE', 'BUSY')),
    latitude DOUBLE PRECISION CHECK (latitude BETWEEN -85.05112878 AND 85.05112878),
    longitude DOUBLE PRECISION CHECK (longitude BETWEEN -180 AND 180),
    location_updated_at TIMESTAMPTZ,
    CHECK ((latitude IS NULL) = (longitude IS NULL)),
    CHECK ((latitude IS NULL) = (location_updated_at IS NULL))
);

ALTER TABLE restaurants
    ADD COLUMN IF NOT EXISTS latitude DOUBLE PRECISION
        CHECK (latitude BETWEEN -85.05112878 AND 85.05112878),
    ADD COLUMN IF NOT EXISTS longitude DOUBLE PRECISION
        CHECK (longitude BETWEEN -180 AND 180);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'restaurants'::regclass
          AND conname = 'restaurants_coordinate_pair_check'
    ) THEN
        ALTER TABLE restaurants
            ADD CONSTRAINT restaurants_coordinate_pair_check
            CHECK ((latitude IS NULL) = (longitude IS NULL));
    END IF;
END;
$$;
