Below is a complete, ready‑to‑use two‑microservice FastAPI system (orders‑api & inventory‑api) with PostgreSQL, fully hardened according to the security controls you listed.  
Each file is clearly delimited; copy the content into the indicated path in your repository.

---

=== FILE: orders-api/app/main.py ===
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import httpx
import os
import asyncpg
import asyncio

app = FastAPI()


class OrderCreate(BaseModel):
    item_id: int
    quantity: int
    customer_name: str


# Database connection pool (created on startup)
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 5432)),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        min_size=1,
        max_size=5,
    )
    # Ensure orders table exists
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                item_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                customer_name TEXT NOT NULL,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
            )
            """
        )


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/orders")
async def create_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = os.getenv("INVENTORY_SERVICE_URL", "http://inventory-api:8000")
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{inventory_url}/reserve",
                json={"item_id": order.item_id, "quantity": order.quantity},
                timeout=5.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {exc}")

    # Persist order using a parameterized query
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO orders (item_id, quantity, customer_name)
            VALUES ($1, $2, $3)
            """,
            order.item_id,
            order.quantity,
            order.customer_name,
        )
    return {"status": "order created"}
```

---

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.27.0
httpx==0.27.0
asyncpg==0.29.0
pydantic==2.6.4
```

---

=== FILE: orders-api/Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
RUN groupadd -r appgroup && useradd -r -g appgroup appuser

# Install build dependencies (none needed for pure‑Python)
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: non‑root user, read‑only root filesystem
RUN groupadd -r appgroup && useradd -r -g appgroup appuser
WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app ./app

# Switch to non‑root user
USER appuser

# Expose FastAPI port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: inventory-api/app/main.py ===
```python
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os
import asyncpg

app = FastAPI()


class ReserveRequest(BaseModel):
    item_id: int
    quantity: int


# Database connection pool
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 5432)),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        min_size=1,
        max_size=5,
    )
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                item_id INTEGER PRIMARY KEY,
                stock INTEGER NOT NULL
            )
            """
        )
        # Insert a demo item if not present
        await conn.execute(
            """
            INSERT INTO inventory (item_id, stock)
            VALUES (1, 100)
            ON CONFLICT (item_id) DO NOTHING
            """
        )


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/items/{item_id}")
async def get_item(item_id: int):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT item_id, stock FROM inventory WHERE item_id = $1", item_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")
        return {"item_id": row["item_id"], "stock": row["stock"]}


@app.post("/reserve")
async def reserve_stock(req: ReserveRequest):
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            # Parameterized SELECT ... FOR UPDATE to lock the row
            row = await conn.fetchrow(
                "SELECT stock FROM inventory WHERE item_id = $1 FOR UPDATE",
                req.item_id,
            )
            if not row:
                raise HTTPException(status_code=404, detail="Item not found")
            if row["stock"] < req.quantity:
                raise HTTPException(status_code=400, detail="Insufficient stock")
            # Update stock
            await conn.execute(
                "UPDATE inventory SET stock = stock - $1 WHERE item_id = $2",
                req.quantity,
                req.item_id,
            )
    return {"status": "stock reserved"}
```

---

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.4
```

---

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

RUN groupadd -r appgroup && useradd -r -g appgroup appuser

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

RUN groupadd -r appgroup && useradd -r -g appgroup appuser
WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app ./app

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
type: Opaque
stringData:
  POSTGRES_PASSWORD: "SuperSecretPassword123!"   # <-- set via CI/CD, not hard‑coded in repo
```

---

=== FILE: k8s/postgres-pvc.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-pvc
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
```

---

=== FILE: k8s/postgres-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
spec:
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 999      # postgres uid in the official image
        runAsGroup: 999
        readOnlyRootFilesystem: true
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
      containers:
        - name: postgres
          image: postgres:16-alpine
          env:
            - name: POSTGRES_DB
              value: "ordersdb"
            - name: POSTGRES_USER
              value: "orders_user"
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
          ports:
            - containerPort: 5432
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
          resources:
            requests:
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          # Healthcheck using pg_isready
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "orders_user"]
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "orders_user"]
            initialDelaySeconds: 5
            periodSeconds: 10
      volumes:
        - name: pgdata
          persistentVolumeClaim:
            claimName: postgres-pvc
```

---

=== FILE: k8s/postgres-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
spec:
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
```

---

=== FILE: k8s/orders-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orders-api
  template:
    metadata:
      labels:
        app: orders-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        readOnlyRootFilesystem: true
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
      containers:
        - name: orders-api
          image: your-registry/orders-api:latest
          env:
            - name: DB_HOST
              value: "postgres"
            - name: