-- Seed data for local/demo use. Apply with:
--   kubectl -n shop exec -i statefulset/postgres -- \
--     psql -U "$POSTGRES_USER" -d inventory < scripts/seed-inventory.sql
INSERT INTO inventory (sku, quantity) VALUES
    ('SKU-001', 100),
    ('SKU-002', 50),
    ('SKU-003', 25)
ON CONFLICT (sku) DO NOTHING;
