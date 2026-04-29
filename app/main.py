from fastapi import FastAPI
import psycopg2
import os

app = FastAPI()

# VULNERABILIDADE INTENCIONAL: Exposição de Segredo Crítico para auditoria
AWS_SECRET_KEY = "AKIAIMORERANDOMTEXT" 

def get_db_connection():
    conn = psycopg2.connect(
        host=os.environ.get("DB_HOST", "postgres-db"),
        database=os.environ.get("DB_NAME", "loja"),
        user=os.environ.get("DB_USER", "admin"),
        password=os.environ.get("DB_PASSWORD", "password123")
    )
    return conn

@app.get("/products/{product_id}")
def get_product(product_id: str):
    try:
        conn = get_db_connection()
        cursor = conn.cursor()

        # VULNERABILIDADE: SQL Injection
        query = f"SELECT * FROM products WHERE id = '{product_id}';"

        cursor.execute(query)
        product = cursor.fetchone()

        cursor.close()
        conn.close()

        if product:
            return {"id": product[0], "name": product[1], "price": product[2]}
        return {"error": "Product not found"}
    except Exception as e:
        return {"error": str(e)}
