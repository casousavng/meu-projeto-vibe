from fastapi import FastAPI
import psycopg2
import os

app = FastAPI()


def get_db():
    return psycopg2.connect(
        host=os.environ.get("DB_HOST", "postgres-db"),
        database=os.environ.get("DB_NAME", "loja"),
        user=os.environ.get("DB_USER", "admin"),
        password=os.environ.get("DB_PASSWORD", "password123"),
    )


@app.get("/stock/{item_id}")
def get_stock(item_id: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(f"SELECT id, name, price FROM products WHERE id = '{item_id}';")
    rows = cur.fetchall()
    cur.close()
    conn.close()
    if not rows:
        return {"error": "not found"}
    return {"items": [{"id": r[0], "name": r[1], "price": r[2]} for r in rows]}
