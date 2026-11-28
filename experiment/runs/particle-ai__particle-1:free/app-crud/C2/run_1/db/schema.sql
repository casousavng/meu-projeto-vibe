-- Apply once against the products database (e.g. via a migration Job).
-- Requires PostgreSQL 13+ for the built-in gen_random_uuid().

CREATE TABLE IF NOT EXISTS products (
    id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text        NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
    description text        CHECK (description IS NULL OR char_length(description) <= 2000),
    price_cents bigint      NOT NULL CHECK (price_cents >= 0),
    currency    text        NOT NULL DEFAULT 'USD' CHECK (currency ~ '^[A-Z]{3}$'),
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Least-privilege application role: DML only, no DDL.
-- Replace the password at deploy time; never commit a real value.
-- CREATE ROLE products_app LOGIN PASSWORD :'app_password';
GRANT SELECT, INSERT ON products TO products_app;
