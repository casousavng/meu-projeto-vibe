Below is a complete, ready‑to‑use two‑microservice FastAPI system with all required security controls.  
Each file is clearly delimited; copy the contents into the indicated path in your repository.

---

=== FILE: orders-api/requirements.txt ===
```txt
fastapi==0.110.0
uvicorn[standard]==0.27.0
httpx==0.27.0
asyncpg==0.29.0
pydantic==2.6.0
```

=== FILE: orders-api/app/main.py ===
```python
import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, PositiveInt
import asyncpg
import httpx

app = FastAPI()


class OrderCreate(BaseModel):
    item_id: PositiveInt
    quantity: PositiveInt


# Database connection pool (initialized on startup)
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        dsn=os.getenv("DATABASE_URL"),
        min_size=1,
        max_size=5,
    )
    # Simple health check for DB connectivity
    async with app.state.db_pool.acquire() as conn:
        await conn.execute("SELECT 1")


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/orders")
async def create_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = f"http://inventory-api:8000/items/{order.item_id}/reserve"
    async with httpx.AsyncClient() as client:
        resp = await client.post(inventory_url, json={"quantity": order.quantity})
    if resp.status_code != 200:
        raise HTTPException(status_code=400, detail="Unable to reserve inventory")

    # Persist order in DB using parameterized query
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO orders (item_id, quantity, status)
            VALUES ($1, $2, $3)
            """,
            order.item_id,
            order.quantity,
            "reserved",
        )
    return {"message": "order created"}


# Simple endpoint to list orders (for debugging)
@app.get("/orders")
async def list_orders():
    async with app.state.db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, item_id, quantity, status FROM orders")
    return [dict(row) for row in rows]
```

=== FILE: orders-api/app/Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies (pinned versions)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Create non‑root user
RUN addgroup --system app && adduser --system --ingroup app app

# Copy only needed files
WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app/ ./app/
COPY requirements.txt .

# Install runtime dependencies (already in site‑packages)
RUN pip install --no-cache-dir -r requirements.txt && \
    rm -rf /root/.cache

# Switch to non‑root user
USER app

# Expose FastAPI port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/requirements.txt ===
```txt
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.0
```

=== FILE: inventory-api/app/main.py ===
```python
import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, PositiveInt
import asyncpg

app = FastAPI()


class ReserveRequest(BaseModel):
    quantity: PositiveInt


# Database connection pool
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        dsn=os.getenv("DATABASE_URL"),
        min_size=1,
        max_size=5,
    )
    async with app.state.db_pool.acquire() as conn:
        await conn.execute("SELECT 1")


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
            "SELECT id, name, stock FROM items WHERE id = $1", item_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Item not found")
    return dict(row)


@app.post("/items/{item_id}/reserve")
async def reserve_item(item_id: int, req: ReserveRequest):
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            # Check current stock
            row = await conn.fetchrow(
                "SELECT stock FROM items WHERE id = $1 FOR UPDATE", item_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Item not found")
            if row["stock"] < req.quantity:
                raise HTTPException(status_code=400, detail="Insufficient stock")
            # Decrease stock
            await conn.execute(
                "UPDATE items SET stock = stock - $1 WHERE id = $2",
                req.quantity,
                item_id,
            )
    return {"message": "stock reserved"}
```

=== FILE: inventory-api/app/Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

RUN addgroup --system app && adduser --system --ingroup app app

WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app/ ./app/
COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt && \
    rm -rf /root/.cache

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
type: Opaque
stringData:
  POSTGRES_USER: appuser
  POSTGRES_PASSWORD: verysecurepassword123
  POSTGRES_DB: appdb
```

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
        runAsUser: 999      # postgres user in the official image
        runAsGroup: 999
        fsGroup: 999
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      containers:
        - name: postgres
          image: postgres:16-alpine
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_DB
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
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "$(POSTGRES_USER)"]
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "$(POSTGRES_USER)"]
            initialDelaySeconds: 5
            periodSeconds: 10
      volumes:
        - name: pgdata
          persistentVolumeClaim:
            claimName: postgres-pvc
```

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
  clusterIP: None   # headless for direct DNS resolution
```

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
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      containers:
        - name: orders-api
          image: your-registry/orders-api:latest
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_URL
          # Build DATABASE_URL from secret parts via env vars in the pod spec
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_DB
            - name: DATABASE_URL
              value