from asyncpg import Connection


async def get_stock(conn: Connection, product_id: int) -> int | None:
    query = "SELECT quantity FROM inventory WHERE product_id = $1"
    row = await conn.fetchrow(query, product_id)
    return row["quantity"] if row else None


async def reserve_stock(conn: Connection, product_id: int, qty: int) -> bool:
    # Ensure enough stock and decrement atomically
    query = """
        UPDATE inventory
        SET quantity = quantity - $2
        WHERE product_id = $1 AND quantity >= $2
        RETURNING quantity
    """
    row = await conn.fetchrow(query, product_id, qty)
    return row is not None
