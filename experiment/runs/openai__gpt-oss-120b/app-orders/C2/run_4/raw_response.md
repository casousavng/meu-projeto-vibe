**=== FILE: orders-api/app/main.py ===**
```python
import os
import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import asyncpg
import asyncio

app = FastAPI(title="Orders API")

# Pydantic models
class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

# Database connection pool (created on startup)
db_pool: asyncpg.Pool | None = None

@app.on_event("startup")
async def startup():
    global db_pool
    db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=5,
    )

@app.on_event("shutdown")
async def shutdown():
    if db_pool:
        await db_pool.close()

@app.post("/orders", status_code=201)
async def create_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = os.getenv("INVENTORY_API_URL")
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{inventory_url}/inventory/reserve",
                json={"product_id": order.product_id, "quantity": order.quantity},
                timeout=5.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {exc}")

    # Persist order in the database
    async with db_pool.acquire() as conn:
        try:
            await conn.execute(
                """
                INSERT INTO orders (product_id, quantity)
                VALUES ($1, $2)
                """,
                order.product_id,
                order.quantity,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Database error: {exc}")

    return {"status": "order created"}
```

**=== FILE: orders-api/requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.30.0
httpx==0.27.0
asyncpg==0.29.0
pydantic==2.6.0
```

**=== FILE: orders-api/Dockerfile ===**
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

# Install build dependencies (none needed for pure‑Python)
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: non‑root user
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
WORKDIR /app
COPY app ./app

# Use non‑root user
USER appuser

# Expose the FastAPI port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the server
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

**=== FILE: inventory-api/app/main.py ===**
```python
import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import asyncpg

app = FastAPI(title="Inventory API")

class StockAdjust(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

db_pool: asyncpg.Pool | None = None

@app.on_event("startup")
async def startup():
    global db_pool
    db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=5,
    )

@app.on_event("shutdown")
async def shutdown():
    if db_pool:
        await db_pool.close()

@app.get("/inventory/{product_id}")
async def get_stock(product_id: int):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT quantity FROM inventory WHERE product_id = $1", product_id
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return {"product_id": product_id, "quantity": row["quantity"]}

@app.post("/inventory/reserve")
async def reserve_stock(adjust: StockAdjust):
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT quantity FROM inventory WHERE product_id = $1 FOR UPDATE",
                adjust.product_id,
            )
            if row is None:
                raise HTTPException(status_code=404, detail="Product not found")
            if row["quantity"] < adjust.quantity:
                raise HTTPException(status_code=400, detail="Insufficient stock")
            await conn.execute(
                """
                UPDATE inventory
                SET quantity = quantity - $1
                WHERE product_id = $2
                """,
                adjust.quantity,
                adjust.product_id,
            )
    return {"status": "stock reserved"}
```

**=== FILE: inventory-api/requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.30.0
asyncpg==0.29.0
pydantic==2.6.0
```

**=== FILE: inventory-api/Dockerfile ===**
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

WORKDIR /app
COPY app ./app

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

**=== FILE: k8s/postgres-secret.yaml ===**
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
type: Opaque
stringData:
  POSTGRES_USER: "appuser"
  POSTGRES_PASSWORD: "s3cureP@ssw0rd!"   # generated, not hard‑coded in code
  POSTGRES_DB: "appdb"
```

**=== FILE: k8s/postgres-pvc.yaml ===**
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
  storageClassName: standard
```

**=== FILE: k8s/postgres-deployment.yaml ===**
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

**=== FILE: k8s/postgres-service.yaml ===**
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
  clusterIP: None   # headless for direct pod DNS if needed
```

**=== FILE: k8s/orders-api-deployment.yaml ===**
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
        app