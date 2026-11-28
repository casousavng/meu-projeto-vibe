"""Parameterized SQL statements.

Placeholders ($1, $2, ...) are bound by asyncpg; values are never
interpolated into the SQL string.
"""

SELECT_PRODUCT_BY_ID = """
    SELECT id, name, description, price_cents, created_at
    FROM products
    WHERE id = $1
"""

INSERT_PRODUCT = """
    INSERT INTO products (name, description, price_cents)
    VALUES ($1, $2, $3)
    RETURNING id, name, description, price_cents, created_at
"""
