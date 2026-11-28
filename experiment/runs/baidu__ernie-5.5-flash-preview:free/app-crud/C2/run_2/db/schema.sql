-- ===========================================================================
-- products schema + least-privilege bootstrap
-- ===========================================================================
-- Apply ONCE, as a superuser, against the `products` database:
--     psql "$DATABASE_URL" -f db/schema.sql
-- The API role never needs DDL privileges.

BEGIN;

CREATE TABLE IF NOT EXISTS products (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        TEXT        NOT NULL,
    description TEXT,
    price_cents INTEGER     NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT products_name_len    CHECK (length(btrim(name)) BETWEEN 1 AND 200),
    CONSTRAINT products_desc_len    CHECK (description IS NULL OR length(description) <= 2000),
    CONSTRAINT products_price_range CHECK (price_cents BETWEEN 0 AND 100000000)
);

CREATE INDEX IF NOT EXISTS products_name_lower_idx ON products (lower(name));

-- ---------------------------------------------------------------------------
-- Least-privilege role used by the API.
-- The password MUST come from the Kubernetes Secret, never from this file.
-- Uncomment and run once, substituting the value obtained with:
--   kubectl -n products get secret products-api-db \
--     -o jsonpath='{.data.PG_PASSWORD}' | base64 -d
-- ---------------------------------------------------------------------------
-- DO $$
-- BEGIN
--   IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'products_api') THEN
--     CREATE ROLE products_api LOGIN PASSWORD 'REPLACE_WITH_SECRET_VALUE';
--   END IF;
-- END $$;
--
-- REVOKE ALL ON SCHEMA public FROM PUBLIC;
-- GRANT CONNECT ON DATABASE products TO products_api;
-- GRANT USAGE  ON SCHEMA public   TO products_api;
-- GRANT SELECT, INSERT ON products TO products_api;
-- GRANT USAGE, SELECT  ON SEQUENCE products_id_seq TO products_api;

COMMIT;
