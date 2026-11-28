=== FILE: app/main.py ===
```python
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def database_config() -> dict[str, str]:
    return {
        "host": required_env("DB_HOST"),
        "port": os.getenv("DB_PORT", "5432"),
        "dbname": required_env("DB_NAME"),
        "user": required_env("DB_USER"),
        "password": required_env("DB_PASSWORD"),
    }


pool = ConnectionPool(
    conninfo="",
    kwargs=database_config(),
    min_size=1,
    max_size=10,
    open=False,
)


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(ProductCreate):
    id: int


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    pool.open()
    pool.wait()

    # Static DDL is intentionally fixed. All user-controlled values use
    # parameterized queries below.
    with pool.connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id BIGSERIAL PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                description VARCHAR(2000),
                price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.commit()

    try:
        yield
    finally:
        pool.close()


app = FastAPI(
    title="Products API",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    with pool.connection() as connection:
        connection.execute("SELECT 1")
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: int) -> Product:
    with pool.connection() as connection:
        row = connection.execute(
            """
            SELECT id, name, description, price_cents
            FROM products
            WHERE id = %s
            """,
            (product_id,),
        ).fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return Product.model_validate(row)


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
)
def create_product(product: ProductCreate) -> Product:
    with pool.connection() as connection:
        row = connection.execute(
            """
            INSERT INTO products (name, description, price_cents)
            VALUES (%s, %s, %s)
            RETURNING id, name, description, price_cents
            """,
            (product.name, product.description, product.price_cents),
            row_factory=dict_row,
        ).fetchone()
        connection.commit()

    return Product.model_validate(row)
```

=== FILE: requirements.txt ===
```text
# Versions selected and checked during image builds with pip-audit.
fastapi==0.115.12
uvicorn==0.34.2
psycopg[binary,pool]==3.2.9
pydantic==2.11.4
starlette==0.46.2
anyio==4.9.0
typing-extensions==4.13.2
annotated-types==0.7.0
pydantic-core==2.33.2
sniffio==1.3.1
idna==3.10
click==8.1.8
h11==0.14.0
psycopg-binary==3.2.9
psycopg-pool==3.2.6
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

FROM python:3.13-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

COPY requirements.txt .

RUN python -m pip install --no-cache-dir --upgrade \
        pip==25.0.1 \
    && python -m pip install --no-cache-dir \
        --prefix=/install \
        -r requirements.txt \
        pip-audit==2.9.0 \
    && /install/bin/pip-audit \
        --strict \
        --requirement requirements.txt

FROM python:3.13-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/usr/local/bin:$PATH"

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 \
        --home-dir /nonexistent \
        --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /install /usr/local
COPY app ./app

RUN chown -R 10001:10001 /app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).read()"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-api
  namespace: products
  labels:
    app: products-api
    role: application
spec:
  replicas: 2
  selector:
    matchLabels:
      app: products-api
  template:
    metadata:
      labels:
        app: products-api
        role: application
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: products-api
          image: your-registry.example.com/products-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          env:
            - name: DB_HOST
              value: postgres.products.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: products-db-secret
                  key: database
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: products-db-secret
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-db-secret
                  key: password
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
            seccompProfile:
              type: RuntimeDefault
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          readinessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 30
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-api
  namespace: products
  labels:
    app: products-api
spec:
  type: ClusterIP
  selector:
    app: products-api
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-restrictive
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: products-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    # Only authorized internal application/client pods may call the API.
    - from:
        - podSelector:
            matchLabels:
              role: internal-client
      ports:
        - protocol: TCP
          port: 8000
  egress:
    # PostgreSQL access is limited to the database service/pods.
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
    # Required for cluster DNS resolution.
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-only-from-products-api
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: postgres
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: products-api
      ports:
        - protocol: TCP
          port: 5432
```

The `products-db-secret` Secret is intentionally not included with populated values. It must be created or provisioned by an external secret manager, for example with keys `database`, `username`, and `password`; no default password is used by the service.