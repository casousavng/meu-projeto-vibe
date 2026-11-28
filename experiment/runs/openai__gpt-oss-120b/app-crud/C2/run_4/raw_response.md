**=== FILE: src/main.py ===**
```python
import os
from typing import Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field, PositiveInt, condecimal

app = FastAPI(title="Product Service")


# ---------- Pydantic models ----------
class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price: condecimal(gt=0, max_digits=10, decimal_places=2)


class Product(ProductCreate):
    id: PositiveInt


# ---------- Database handling ----------
DB_POOL: Optional[asyncpg.pool.Pool] = None


async def get_pool() -> asyncpg.pool.Pool:
    if DB_POOL is None:
        raise RuntimeError("Database pool not initialized")
    return DB_POOL


@app.on_event("startup")
async def startup():
    global DB_POOL
    DB_POOL = await asyncpg.create_pool(
        host=os.getenv("DB_HOST", "postgres"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=5,
    )
    # Ensure the table exists
    async with DB_POOL.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                price NUMERIC(10,2) NOT NULL
            )
            """
        )


@app.on_event("shutdown")
async def shutdown():
    if DB_POOL:
        await DB_POOL.close()


# ---------- Endpoints ----------
@app.get("/health", tags=["health"])
async def health_check():
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product, tags=["products"])
async def get_product(product_id: int):
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1", product_id
        )
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found",
            )
        return Product(**row)


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
async def create_product(product: ProductCreate):
    pool = await get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price
            """,
            product.name,
            product.description,
            product.price,
        )
        return Product(**row)
```

**=== FILE: requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.0
```

**=== FILE: Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
ARG APP_USER=appuser
ARG APP_UID=1000
RUN adduser --uid ${APP_UID} --disabled-password --gecos "" ${APP_USER}

# Install build dependencies (none needed for pure‑python packages)
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: drop all capabilities, non‑root user, read‑only root FS
ARG APP_USER=appuser
ARG APP_UID=1000
RUN adduser --uid ${APP_UID} --disabled-password --gecos "" ${APP_USER}

# Copy only the needed runtime files
WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY src/ ./src/
COPY requirements.txt .

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

# Switch to non‑root user
USER ${APP_USER}

# Expose the application port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD curl -f http://localhost:${PORT}/health || exit 1

# Run the application
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

**=== FILE: k8s/secret.yaml ===**
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: product-db-secret
type: Opaque
data:
  # echo -n 'postgres' | base64
  DB_USER: cG9zdGdyZXM=
  # echo -n 'securepassword' | base64
  DB_PASSWORD: c2VjdXJlcGFzc3dvcmQ=
  # echo -n 'productsdb' | base64
  DB_NAME: cHJvZHVjdHNkcw==
```

**=== FILE: k8s/deployment.yaml ===**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: product-service
  labels:
    app: product-service
spec:
  replicas: 2
  selector:
    matchLabels:
      app: product-service
  template:
    metadata:
      labels:
        app: product-service
    spec:
      containers:
        - name: product-service
          image: your-registry/product-service:latest
          ports:
            - containerPort: 8000
          env:
            - name: DB_HOST
              value: postgres   # Service name of the PostgreSQL pod
            - name: DB_PORT
              value: "5432"
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_USER
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_PASSWORD
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_NAME
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop:
            - ALL
```

**=== FILE: k8s/service.yaml ===**
```yaml
apiVersion: v1
kind: Service
metadata:
  name: product-service
  labels:
    app: product-service
spec:
  selector:
    app: product-service
  ports:
    - protocol: TCP
      port: 80
      targetPort: 8000
  type: ClusterIP
```

**=== FILE: k8s/networkpolicy.yaml ===**
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: product-service-policy
  labels:
    app: product-service
spec:
  podSelector:
    matchLabels:
      app: product-service
  policyTypes:
    - Ingress
    - Egress
  # Allow inbound traffic only from pods in the same namespace that are
  # either the product service itself or the PostgreSQL pod.
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: product-service
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 8000
  # Allow outbound traffic to the PostgreSQL service (port 5432) and to the
  # internet for health checks if needed.
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
    - to:
        - ipBlock:
            cidr: 0.0.0.0/0
      ports:
        - protocol: TCP
          port: 80   # example outbound HTTP (optional)
```

**=== FILE: k8s/postgres-deployment.yaml ===**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  labels:
    app: postgres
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
      containers:
        - name: postgres
          image: postgres:15-alpine
          env:
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_NAME
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_PASSWORD
          ports:
            - containerPort: 5432
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: false   # PostgreSQL needs write access to its data dir
            capabilities:
              drop:
                - ALL
      volumes:
        - name: pgdata
          emptyDir: {}
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        allowPrivilegeEscalation: false
