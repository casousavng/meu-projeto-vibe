**=== FILE: app/main.py ===**
```python
import os
from typing import Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

app = FastAPI(title="Product Service")


# ---------- Pydantic models ----------
class ProductBase(BaseModel):
    name: str = Field(..., max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price: float = Field(..., gt=0)


class ProductCreate(ProductBase):
    pass


class Product(ProductBase):
    id: int


# ---------- Database connection ----------
@app.on_event("startup")
async def startup():
    """Create a connection pool on startup."""
    app.state.db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST", "postgres"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "products"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        min_size=1,
        max_size=5,
    )
    # Ensure the table exists (idempotent)
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                price NUMERIC NOT NULL
            );
            """
        )


@app.on_event("shutdown")
async def shutdown():
    """Close the connection pool on shutdown."""
    await app.state.db_pool.close()


# ---------- Health endpoint ----------
@app.get("/health", tags=["Health"])
async def health():
    return {"status": "ok"}


# ---------- CRUD endpoints ----------
@app.get("/products/{product_id}", response_model=Product, tags=["Products"])
async def get_product(product_id: int):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1;",
            product_id,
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
    tags=["Products"],
)
async def create_product(product: ProductCreate):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price;
            """,
            product.name,
            product.description,
            product.price,
        )
        return Product(**row)
```

---

**=== FILE: requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.0
```

---

**=== FILE: Dockerfile ===**
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user and group
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid ${GROUP_ID} appgroup && \
    adduser --uid ${USER_ID} --gid ${GROUP_ID} --disabled-password --gecos "" appuser

# Install build dependencies (only needed for pip wheels)
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: drop all capabilities, non‑root user, read‑only root filesystem
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid ${GROUP_ID} appgroup && \
    adduser --uid ${USER_ID} --gid ${GROUP_ID} --disabled-password --gecos "" appuser

# Copy only the needed runtime files from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

WORKDIR /app
COPY app ./app

# Ensure the filesystem is read‑only for the container
VOLUME ["/tmp"]  # writable temp dir for uvicorn logs if needed

ENV PYTHONUNBUFFERED=1
EXPOSE 80

# Healthcheck using the /health endpoint
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost/health || exit 1

USER appuser

# Run the application with uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

---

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
  # echo -n 'StrongP@ssw0rd!' | base64
  DB_PASSWORD: U3Ryb25nUEBzc3cwcmQh
  # echo -n 'postgres' | base64
  DB_NAME: cG9zdGdyZXM=
  # echo -n 'postgres' | base64
  DB_HOST: cG9zdGdyZXM=
  # echo -n '5432' | base64
  DB_PORT: NTQzMg==
```

---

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
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      containers:
        - name: product-service
          image: your-registry/product-service:latest
          ports:
            - containerPort: 80
          env:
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
            - name: DB_HOST
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_HOST
            - name: DB_PORT
              valueFrom:
                secretKeyRef:
                  name: product-db-secret
                  key: DB_PORT
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "250m"
              memory: "256Mi"
          livenessProbe:
            httpGet:
              path: /health
              port: 80
            initialDelaySeconds: 5
            periodSeconds: 30
          readinessProbe:
            httpGet:
              path: /health
              port: 80
            initialDelaySeconds: 5
            periodSeconds: 15
```

---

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
      targetPort: 80
  type: ClusterIP
```

---

**=== FILE: k8s/networkpolicy.yaml ===**
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: product-service-policy
spec:
  podSelector:
    matchLabels:
      app: product-service
  policyTypes:
    - Ingress
    - Egress
  # Allow inbound traffic only from within the same namespace (e.g., other services or ingress controller)
  ingress:
    - from:
        - podSelector: {}   # any pod in the same namespace
  # Allow outbound traffic to the PostgreSQL service (assumed name: postgres) on port 5432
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
            cidr: 0.0.0.0/0   # allow DNS / external calls if needed (optional, can be removed)
```

---

**=== FILE: k8s/postgres-deployment.yaml ===** *(optional – example of the DB side, showing the matching label for the NetworkPolicy)*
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: false   # PostgreSQL needs write access to its