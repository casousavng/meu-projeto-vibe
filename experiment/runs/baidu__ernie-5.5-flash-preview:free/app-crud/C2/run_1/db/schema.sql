-- Apply once against the `products` database (Kubernetes Job, psql, or init container).

CREATE TABLE IF NOT EXISTS products (
    id           BIGSERIAL   PRIMARY KEY,
    name         TEXT        NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 200),
    description  TEXT        CHECK (description IS NULL OR length(description) <= 2000),
    price_cents  BIGINT      NOT NULL CHECK (price_cents BETWEEN 0 AND 1000000000),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS products_created_at_idx ON products (created_at DESC);
