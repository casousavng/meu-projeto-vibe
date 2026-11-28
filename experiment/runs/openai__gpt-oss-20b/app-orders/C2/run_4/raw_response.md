=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.111.0
uvicorn==0.30.1
httpx==0.27.0
psycopg2-binary==2.9.9
pydantic==2.7.1
sqlalchemy==2.0.30
```

=== FILE: orders-api/config.py ===
```python
from pydantic import BaseSettings, Field

class Settings(BaseSettings):
    db_host: str = Field(..., env="POSTGRES_HOST")
    db_port: int = Field(..., env="POSTGRES_PORT")
    db_user: str = Field(..., env="POSTGRES_USER")
    db_password: str = Field(..., env="POSTGRES_PASSWORD")
    db_name: str = Field(..., env="POSTGRES_DB")
    inventory_service_url: str = Field(..., env="INVENTORY_SERVICE_URL")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"

settings = Settings()
```

=== FILE: orders-api/database.py ===
```python
import os
import psycopg2
from psycopg2 import sql
from contextlib import contextmanager
from .config import settings

@contextmanager
def get_connection():
    conn = psycopg2.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        dbname=settings.db_name,
    )
    try:
        yield conn
    finally:
        conn.close()

def init_db():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    item_id INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
        conn.commit()
```

=== FILE: orders-api/models.py ===
```python
# Empty file – placeholder for future ORM models if needed
```

=== FILE: orders-api/schemas.py ===
```python
from pydantic import BaseModel, Field

class OrderCreate(BaseModel):
    item_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderResponse(BaseModel):
    id: int
    item_id: int
    quantity: int
    created_at: str
```

=== FILE: orders-api/crud.py ===
```python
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
```

=== FILE: orders-api/main.py ===
```python
import uvicorn
from fastapi import FastAPI, HTTPException, Depends
import httpx
from . import crud, schemas, config, database

app = FastAPI(title="Orders API")

@app.on_event("startup")
def startup_event():
    database.init_db()

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/orders", response_model=schemas.OrderResponse)
def create_order(order: schemas.OrderCreate):
    # Call inventory service to verify availability
    inventory_url = f"{config.settings.inventory_service_url}/inventory/{order.item_id}"
    try:
        resp = httpx.get(inventory_url, timeout=5.0)
        resp.raise_for_status()
        inventory = resp.json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Inventory service unavailable") from exc

    if inventory["available"] < order.quantity:
        raise HTTPException(status_code=400, detail="Insufficient inventory")

    # Persist order
    order_record = crud.create_order(order)
    return schemas.OrderResponse(
        id=order_record[0],
        item_id=order_record[1],
        quantity=order_record[2],
        created_at=order_record[3].isoformat(),
    )

if __name__ == "__main__":
    uvicorn.run("orders_api.main:app", host="0.0.0.0", port=8000, reload=True)
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Create non‑root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Install dependencies
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Set permissions
RUN chown -R appuser:appgroup /app

# Switch to non‑root user
USER appuser

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "orders_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.111.0
uvicorn==0.30.1
psycopg2-binary==2.9.9
pydantic==2.7.1
sqlalchemy==2.0.30
```

=== FILE: inventory-api/config.py ===
```python
from pydantic import BaseSettings, Field

class Settings(BaseSettings):
    db_host: str = Field(..., env="POSTGRES_HOST")
    db_port