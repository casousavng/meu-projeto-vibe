from .database import get_connection
from .schemas import OrderCreate

def create_order(order: OrderCreate):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO orders (item_id, quantity)
                VALUES (%s, %s)
                RETURNING id, item_id, quantity, created_at;
                """,
                (order.item_id, order.quantity),
            )
            result = cur.fetchone()
        conn.commit()
    return result
