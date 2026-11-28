=== FILE: app/main.py ===
```python
import os
from contextlib import asynccontextmanager
from decimal import Decimal

import psycopg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def database_connection():
    return psycopg.connect(
        host=required_env("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=required_env("DB_NAME"),
        user=required_env("DB_USER"),
        password=required_env("DB_PASSWORD"),
        connect_timeout=5,
    )


def initialize_database() -> None:
    with database_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id BIGSERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT,
                    price NUMERIC(12, 2) NOT NULL CHECK (price >= 0),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(title="Products API", version="1.0.0", lifespan=lifespan)


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=5000)
    price: Decimal = Field(ge=0, decimal_places=2, max_digits=12)


class Product(ProductCreate):
    id: int


@app.get("/healthz", include_in_schema=False)
def healthz():
    try:
        with database_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        return {"status": "ok"}
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="database unavailable",
        )


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: int):
    with database_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, name, description, price
                FROM products
                WHERE id = %s
                """,
                (product_id,),
            )
            row = cursor.fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="product not found",
        )

    return Product(
        id=row[0],
        name=row[1],
        description=row[2],
        price=row[3],
    )


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
)
def create_product(product: ProductCreate):
    with database_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO products (name, description, price)
                VALUES (%s, %s, %s)
                RETURNING id, name, description, price
                """,
                (product.name, product.description, product.price),
            )
            row = cursor.fetchone()

    return Product(
        id=row[0],
        name=row[1],
        description=row[2],
        price=row[3],
    )
```

=== FILE: requirements.txt ===
```text
annotated-types==0.7.0
anyio==4.8.0
fastapi==0.115.6
h11==0.14.0
psycopg[binary]==3.2.3
pydantic==2.10.5
pydantic-core==2.27.2
sniffio==1.3.1
starlette==0.45.3
typing-extensions==4.12.2
uvicorn==0.34.0
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /nonexistent --shell /usr/sbin/nologin app

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --requirement requirements.txt

COPY app ./app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: product-api
  labels:
    app: product-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: product-api
  template:
    metadata:
      labels:
        app: product-api
    spec:
      automountServiceAccountToken: false
      containers:
        - name: product-api
          image: example/product-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: products
            - name: DB_USER
              value: products_app
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: product-db-credentials
                  key: password
                  optional: false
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
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: product-api
  labels:
    app: product-api
spec:
  type: ClusterIP
  selector:
    app: product-api
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/networkpolicy-api.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: product-api-restrictive
spec:
  podSelector:
    matchLabels:
      app: product-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: default
          podSelector:
            matchLabels:
              network-access: product-api
      ports:
        - protocol: TCP
          port: 8000
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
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
```

=== FILE: k8s/networkpolicy-postgres.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-only-from-product-api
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
              app: product-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: k8s/secret-instructions.yaml ===
```yaml
# Do not commit database credentials to source control.
# Create this Secret through an external secret manager, sealed-secret
# controller, or another deployment-time secret-injection mechanism.
#
# Example using a shell-provided value:
#
# kubectl create secret generic product-db-credentials \
#   --from-literal=password="${PRODUCT_DB_PASSWORD}"
#
# The PRODUCT_DB_PASSWORD environment variable must be supplied by the
# deployment environment and must not contain a default or repository value.
```

Use a vulnerability scanner such as Trivy or Grype in CI against the exact image and dependency lock set; CVE status changes over time, so dependency and base-image pins should be refreshed through a controlled update process.