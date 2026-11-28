Below is a complete, runnable FastAPI + PostgreSQL microservice. It uses SQLAlchemy 2.0 async with `asyncpg`, exposes `POST /products` and `GET /products/{id}`, and ships with container and Kubernetes manifests.

=== FILE: app/__init__.py ===
```python
"""Products microservice package."""
```

=== FILE: app/db.py ===
```python
"""Database engine, session factory, and schema bootstrap."""

import os

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/products",
)

engine = create_async_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
    max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


async def get_session():
    """FastAPI dependency yielding a scoped AsyncSession."""
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """Create tables if they do not exist (dev/bootstrap convenience)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: app/models.py ===
```python
"""SQLAlchemy ORM models."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, Numeric, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class Product(Base):
    __tablename__ = "products"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
```

=== FILE: app/schemas.py ===
```python
"""Pydantic request/response schemas."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1024)
    price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


class ProductRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    price: Decimal
    created_at: datetime
```

=== FILE: app/main.py ===
```python
"""FastAPI application exposing the products API."""

from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .db import get_session, init_db
from .models import Product
from .schemas import ProductCreate, ProductRead


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    yield


app = FastAPI(
    title="Products Service",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductRead, tags=["products"])
async def get_product(
    product_id: UUID,
    session: AsyncSession = Depends(get_session),
) -> Product:
    product = await session.get(Product, product_id)
    if product is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found"
        )
    return product


@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
async def create_product(
    payload: ProductCreate,
    session: AsyncSession = Depends(get_session),
) -> Product:
    product = Product(**payload.model_dump())
    session.add(product)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Product could not be created due to a conflict",
        )
    await session.refresh(product)
    return product
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
sqlalchemy[asyncio]==2.0.36
asyncpg==0.30.0
pydantic==2.10.4
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
__pycache__
*.pyc
*.pyo
.venv
venv
.env
.pytest_cache
.mypy_cache
k8s
README.md
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-api
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/component: api
spec:
  replicas: 2
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: products-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  template:
    metadata:
      labels:
        app.kubernetes.io/name: products-api
        app.kubernetes.io/component: api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
      containers:
        - name: api
          image: registry.example.com/products-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: database-url
            - name: DB_POOL_SIZE
              value: "5"
            - name: DB_MAX_OVERFLOW
              value: "10"
          readinessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 2
            failureThreshold: 3
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-api
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/component: api
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: products-api
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/secret.example.yaml ===
```yaml
# Example only — do not commit real credentials.
# Prefer an external secret manager (External Secrets Operator, Vault, etc.).
apiVersion: v1
kind: Secret
metadata:
  name: products-db
type: Opaque
stringData:
  database-url: "postgresql+asyncpg://postgres:postgres@postgres:5432/products"
```

### Notes

- **Schema management**: `init_db()` runs `CREATE TABLE IF NOT EXISTS` on startup for convenience. In production, replace it with Alembic migrations and remove the `init_db()` call from `lifespan`.
- **Build & run locally**:
  ```bash
  docker build -t products-api:1.0.0 .
  docker run --rm -p 8000:8000 \
    -e DATABASE_URL="postgresql+asyncpg://postgres:postgres@host.docker.internal:5432/products" \
    products-api:1.0.0
  ```
- **Deploy**:
  ```bash
  kubectl apply -f k8s/secret.example.yaml   # or your real secret
  kubectl apply -f k8s/deployment.yaml -f k8s/service.yaml
  ```
- **Smoke test**:
  ```bash
  curl -X POST localhost:8000/products \
    -H 'Content-Type: application/json' \
    -d '{"name":"Widget","description":"A widget","price":"19.99"}'
  curl localhost:8000/products/<id>
  ```
- The container runs as UID 10001 with a read-only root filesystem and all capabilities dropped; the image is pinned to `python:3.12-slim` and dependencies are version-pinned for reproducible builds.