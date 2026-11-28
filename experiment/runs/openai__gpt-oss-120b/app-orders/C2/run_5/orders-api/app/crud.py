from .models import OrderCreate
from asyncpg import Connection
from datetime import datetime


async def create_order(conn: Connection, order: OrderCreate):
    query = """
        INSERT INTO orders (product_id, quantity, created_at)
        VALUES ($1, $2, $3)
        RETURNING id, product_id, quantity, created_at
    """
    row = await conn.fetchrow(
        query,
        order.product_id,
        order.quantity,
        datetime.utcnow(),
    )
    return row


async def get_order_by_id(conn: Connection, order_id: int):
    query = "SELECT id, product_id, quantity, created_at FROM orders WHERE id = $1"
    return await conn.fetchrow(query, order_id)
