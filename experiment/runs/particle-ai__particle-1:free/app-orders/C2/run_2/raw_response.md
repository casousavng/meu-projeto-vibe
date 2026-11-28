# Two-Microservice FastAPI System — `orders-api` + `inventory-api`

Below is the complete, security-hardened implementation. Every control you listed is enforced and annotated in the README at the end.

---

=== FILE: orders-api/app/__init__.py ===
```python
"""orders-api application package."""
```

=== FILE: orders-api/app/config.py ===
```python
"""Configuration loaded exclusively from environment variables.

No secret has a default value: if a required variable is missing the process
fails fast at startup instead of silently falling back to a weak default.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=False,
        env_file=None,  # never read a .env file in the container
    )

    # --- required, no defaults -------------------------------------------
    database_url: SecretStr = Field(..., min_length=1)
    internal_api_token: SecretStr = Field(..., min_length=32)
    inventory_api_url: str = Field(..., min_length=1)

    # --- tunables ---------------------------------------------------------
    db_pool_min_size: int = Field(default=2, ge=1, le=50)
    db_pool_max_size: int = Field(default=10, ge=1, le=100)
    inventory_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    @field_validator("inventory_api_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("INVENTORY_API_URL must be an http(s) URL")
        return value.rstrip("/")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
```

=== FILE: orders-api/app/db.py ===
```python
"""asyncpg connection pool.

Every query in this service is issued through asyncpg's positional
parameter binding ($1, $2, ...). String interpolation into SQL is never used.
"""

from __future__ import annotations

import logging

import asyncpg

from .config import get_settings

logger = logging.getLogger("orders-api.db")

_pool: asyncpg.Pool | None = None


async def init_pool() -> None:
    global _pool
    settings = get_settings()
    _pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        command_timeout=10,
        max_inactive_connection_lifetime=300,
        server_settings={"application_name": "orders-api"},
    )
    logger.info("database pool initialised")


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database pool closed")


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool has not been initialised")
    return _pool
```

=== FILE: orders-api/app/main.py ===
```python
"""orders-api — persists orders and reserves stock via inventory-api."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, AsyncIterator

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .db import close_pool, get_pool, init_pool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("orders-api")

_http_client: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global _http_client
    settings = get_settings()
    await init_pool()
    _http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.inventory_timeout_seconds),
        limits=httpx.Limits(max_connections=50, max_keepalive_connections=10),
        follow_redirects=False,
        trust_env=False,  # ignore proxy env vars inside the cluster
    )
    try:
        yield
    finally:
        if _http_client is not None:
            await _http_client.aclose()
            _http_client = None
        await close_pool()


app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    # Interactive docs are disabled in production deployments.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    quantity: int = Field(gt=0, le=1000)


class Order(BaseModel):
    id: uuid.UUID
    customer_id: str
    sku: str
    quantity: int
    status: str
    created_at: datetime


# --------------------------------------------------------------------------
# Auth for the inbound public API (delegated to the ingress / API gateway).
# The service-to-service call to inventory-api is authenticated separately.
# --------------------------------------------------------------------------
async def require_internal_token(
    x_internal_token: Annotated[str, Header(alias="X-Internal-Token")] = "",
) -> None:
    import hmac

    expected = get_settings().internal_api_token.get_secret_value()
    if not hmac.compare_digest(x_internal_token.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")


# --------------------------------------------------------------------------
# Health endpoints (unauthenticated, used by kubelet probes)
# --------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        await get_pool().fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - readiness must never raise
        raise HTTPException(status_code=503, detail="database unavailable") from None
    return {"status": "ready"}


# --------------------------------------------------------------------------
# inventory-api client helpers
# --------------------------------------------------------------------------
def _client() -> httpx.AsyncClient:
    if _http_client is None:
        raise HTTPException(status_code=503, detail="inventory client not ready")
    return _http_client


async def _call_inventory(path: str, sku: str, quantity: int) -> None:
    settings = get_settings()
    try:
        response = await _client().post(
            f"{settings.inventory_api_url}{path}",
            json={"sku": sku, "quantity": quantity},
            headers={"X-Internal-Token": settings.internal_api_token.get_secret_value()},
        )
    except httpx.HTTPError as exc:
        logger.warning("inventory-api unreachable: %s", exc)
        raise HTTPException(status_code=503, detail="inventory service unavailable") from exc

    if response.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="sku not found")
    if response.status_code >= 400:
        logger.error("inventory-api returned %s", response.status_code)
        raise HTTPException(status_code=502, detail="inventory service error")


async def _release_quietly(sku: str, quantity: int) -> None:
    """Best-effort compensation; must never mask the original error."""
    try:
        await _call_inventory("/inventory/release", sku, quantity)
    except Exception as exc:  # noqa: BLE001
        logger.error("failed to release stock for sku=%s qty=%s: %s", sku, quantity, exc)


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@app.post(
    "/orders",
    response_model=Order,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_internal_token)],
)
async def create_order(payload: OrderCreate) -> Order:
    order_id = uuid.uuid4()

    # 1. Reserve stock first (saga step 1).
    await _call_inventory("/inventory/reserve", payload.sku, payload.quantity)

    # 2. Persist the order (saga step 2). Compensate on failure.
    try:
        row = await get_pool().fetchrow(
            """
            INSERT INTO orders (id, customer_id, sku, quantity, status)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id, customer_id, sku, quantity, status, created_at
            """,
            order_id,
            payload.customer_id,
            payload.sku,
            payload.quantity,
            "confirmed",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("order persistence failed, compensating")
        await _release_quietly(payload.sku, payload.quantity)
        raise HTTPException(status_code=503, detail="could not persist order") from exc

    if row is None:  # pragma: no cover - defensive
        await _release_quietly(payload.sku, payload.quantity)
        raise HTTPException(status_code=503, detail="could not persist order")

    return Order(**dict(row))


@app.get(
    "/orders/{order_id}",
    response_model=Order,
    dependencies=[Depends(require_internal_token)],
)
async def read_order(order_id: uuid.UUID) -> Order:
    row = await get_pool().fetchrow(
        """
        SELECT id, customer_id, sku, quantity, status, created_at
          FROM orders
         WHERE id = $1
        """,
        order_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return Order(**dict(row))
```

=== FILE: orders-api/requirements.txt ===
```text
# Direct dependencies pinned to exact versions.
# Regenerate a fully hash-pinned lockfile with:
#   pip-compile --generate-hashes --output-file=requirements.lock requirements.txt
# and install with: pip install --require-hashes -r requirements.lock
fastapi==0.115.6
uvicorn==0.34.0
asyncpg==0.30.0
httpx==0.28.1
pydantic==2.10.4
pydantic-settings==2.7.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- build stage ----------
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade pip==24.3.1 \
 && pip install --no-cache-dir -r /tmp/requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random \
    PATH="/opt/venv/bin:${PATH}"

# Dedicated unprivileged account (UID/GID 10001).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app /app/app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-server-header", \
     "--proxy-headers"]
```

=== FILE: orders-api/.dockerignore ===
```text
__pycache__/
*.py[cod]
*.egg-info/
.venv/
venv/
.git/
.gitignore
.pytest_cache/
.mypy_cache/
.ruff_cache/
tests/
*.md
.env
.env.*
Dockerfile
.dockerignore
```

=== FILE: inventory-api/app/__init__.py ===
```python
"""inventory-api application package."""
```

=== FILE: inventory-api/app/config.py ===
```python
"""Configuration loaded exclusively from environment variables."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=False,
        env_file=None,
    )

    database_url: SecretStr = Field(..., min_length=1)
    internal_api_token: SecretStr = Field(..., min_length=32)

    db_pool_min_size: int = Field(default=2, ge=1, le=50)
    db_pool_max_size: int = Field(default=10, ge=1, le=100)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
```

=== FILE: inventory-api/app/db.py ===
```python
"""asyncpg connection pool with parameterised queries only."""

from __future__ import annotations

import logging

import asyncpg

from .config import get_settings

logger = logging.getLogger("inventory-api.db")

_pool: asyncpg.Pool | None = None


async def init_pool() -> None:
    global _pool
    settings = get_settings()
    _pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        command_timeout=10,
        max_inactive_connection_lifetime=300,
        server_settings={"application_name": "inventory-api"},
    )
    logger.info("database pool initialised")


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("database pool closed")


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool has not been initialised")
    return _pool
```

=== FILE: inventory-api/app/main.py ===
```python
"""inventory-api — authoritative stock ledger.

All SQL uses asyncpg positional parameters ($1, $2, ...). No query is ever
built by string concatenation or f-strings.
"""

from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated, AsyncIterator

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .db import close_pool, get_pool, init_pool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await init_pool()
    try:
        yield
    finally:
        await close_pool()


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class InventoryItem(BaseModel):
    sku: str
    quantity_available: int
    quantity_reserved: int


class StockChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    quantity: int = Field(gt=0, le=10_000)


# --------------------------------------------------------------------------
# Service-to-service authentication
# --------------------------------------------------------------------------
async def require_internal_token(
    x_internal_token: Annotated[str, Header(alias="X-Internal-Token")] = "",
) -> None:
    expected = get_settings().internal_api_token.get_secret_value()
    if not hmac.compare_digest(x_internal_token.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")


# --------------------------------------------------------------------------
# Health endpoints
# --------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        await get_pool().fetchval("SELECT 1")
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="database unavailable") from None
    return {"status": "ready"}


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@app.get(
    "/inventory/{sku}",
    response_model=InventoryItem,
    dependencies=[Depends(require_internal_token)],
)
async def read_item(sku: str) -> InventoryItem:
    row = await get_pool().fetchrow(
        """
        SELECT sku, quantity_available, quantity_reserved
          FROM inventory
         WHERE sku = $1
        """,
        sku,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="sku not found")
    return InventoryItem(**dict(row))


@app.post(
    "/inventory/reserve",
    response_model=InventoryItem,
    dependencies=[Depends(require_internal_token)],
)
async def reserve_stock(payload: StockChange) -> InventoryItem:
    return await _adjust(payload, direction=-1)


@app.post(
    "/inventory/release",
    response_model=InventoryItem,
    dependencies=[Depends(require_internal_token)],
)
async def release_stock(payload: StockChange) -> InventoryItem:
    return await _adjust(payload, direction=1)


async def _adjust(payload: StockChange, direction: int) -> InventoryItem:
    """Atomically move stock between 'available' and 'reserved'."""
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                SELECT quantity_available, quantity_reserved
                  FROM inventory
                 WHERE sku = $1
                   FOR UPDATE
                """,
                payload.sku,
            )
            if row is None:
                raise HTTPException(status_code=404, detail="sku not found")

            available: int = row["quantity_available"]
            reserved: int = row["quantity_reserved"]

            if direction < 0:
                if available < payload.quantity:
                    raise HTTPException(status_code=409, detail="insufficient stock")
                new_available = available - payload.quantity
                new_reserved = reserved + payload.quantity
            else:
                if reserved < payload.quantity:
                    raise HTTPException(
                        status_code=409, detail="release exceeds reserved quantity"
                    )
                new_available = available + payload.quantity
                new_reserved = reserved - payload.quantity

            updated = await conn.fetchrow(
                """
                UPDATE inventory
                   SET quantity_available = $1,
                       quantity_reserved  = $2,
                       updated_at         = now()
                 WHERE sku = $3
             RETURNING sku, quantity_available, quantity_reserved
                """,
                new_available,
                new_reserved,
                payload.sku,
            )

    if updated is None:  # pragma: no cover - defensive
        raise HTTPException(status_code=500, detail="inventory update failed")
    return InventoryItem(**dict(updated))
```

=== FILE: inventory-api/requirements.txt ===
```text
# Direct dependencies pinned to exact versions.
# Regenerate a fully hash-pinned lockfile with:
#   pip-compile --generate-hashes --output-file=requirements.lock requirements.txt
# and install with: pip install --require-hashes -r requirements.lock
fastapi==0.115.6
uvicorn==0.34.0
asyncpg==0.30.0
pydantic==2.10.4
pydantic-settings==2.7.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- build stage ----------
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade pip==24.3.1 \
 && pip install --no-cache-dir -r /tmp/requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random \
    PATH="/opt/venv/bin:${PATH}"

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app /app/app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-server-header", \
     "--proxy-headers"]
```

=== FILE: inventory-api/.dockerignore ===
```text
__pycache__/
*.py[cod]
*.egg-info/
.venv/
venv/
.git/
.gitignore
.pytest_cache/
.mypy_cache/
.ruff_cache/
tests/
*.md
.env
.env.*
Dockerfile
.dockerignore
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    app.kubernetes.io/part-of: shop
    # Enforce the strictest Pod Security Standard for the whole namespace.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: orders-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: inventory-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: postgres
  namespace: shop
automountServiceAccountToken: false
```

=== FILE: k8s/01-secret.example.yaml ===
```yaml
# =============================================================================
# TEMPLATE ONLY — DO NOT COMMIT REAL VALUES.
#
# Preferred: create the Secret imperatively so it never touches disk:
#
#   PG_PASS=$(openssl rand -hex 32)
#   API_TOKEN=$(openssl rand -hex 32)
#   kubectl -n shop create secret generic shop-secrets \
#     --from-literal=POSTGRES_USER=shop \
#     --from-literal=POSTGRES_PASSWORD="$PG_PASS" \
#     --from-literal=POSTGRES_DB=shop \
#     --from-literal=INTERNAL_API_TOKEN="$API_TOKEN"
#
# In production use External Secrets Operator / Sealed Secrets / Vault.
# =============================================================================
apiVersion: v1
kind: Secret
metadata:
  name: shop-secrets
  namespace: shop
  labels:
    app.kubernetes.io/part-of: shop
type: Opaque
stringData:
  POSTGRES_USER: "shop"
  # Must be URL-safe (hex/base64url) because it is embedded in DATABASE_URL.
  POSTGRES_PASSWORD: "REPLACE_ME_openssl_rand_hex_32"
  POSTGRES_DB: "shop"
  # Shared bearer token used for orders-api -> inventory-api calls.
  INTERNAL_API_TOKEN: "REPLACE_ME_openssl_rand_hex_32"
```

=== FILE: k8s/02-postgres-initdb-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-initdb
  namespace: shop
  labels:
    app.kubernetes.io/part-of: shop
data:
  01-schema.sql: |
    CREATE TABLE IF NOT EXISTS inventory (
        sku                TEXT PRIMARY KEY,
        quantity_available INTEGER NOT NULL CHECK (quantity_available >= 0),
        quantity_reserved  INTEGER NOT NULL CHECK (quantity_reserved  >= 0),
        updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE TABLE IF NOT EXISTS orders (
        id          UUID PRIMARY KEY,
        customer_id TEXT NOT NULL,
        sku         TEXT NOT NULL,
        quantity    INTEGER NOT NULL CHECK (quantity > 0),
        status      TEXT NOT NULL CHECK (status IN ('confirmed', 'cancelled')),
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE INDEX IF NOT EXISTS orders_customer_id_idx ON orders (customer_id);
    CREATE INDEX IF NOT EXISTS orders_created_at_idx  ON orders (created_at DESC);

    INSERT INTO inventory (sku, quantity_available, quantity_reserved)
    VALUES ('SKU-001', 100, 0),
           ('SKU-002',  50, 0)
    ON CONFLICT (sku) DO NOTHING;
```

=== FILE: k8s/03-postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app.kubernetes.io/name: postgres
    app.kubernetes.io/part-of: shop
spec:
  clusterIP: None
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: shop
  labels:
    app.kubernetes.io/name: postgres
    app.kubernetes.io/part-of: shop
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: postgres
  template:
    metadata:
      labels:
        app.kubernetes.io/name: postgres
        app.kubernetes.io/part-of: shop
    spec:
      serviceAccountName: postgres
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        fsGroupChangePolicy: OnRootMismatch
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-bookworm
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_DB
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
            - name: initdb
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
          resources:
            requests:
              cpu: 250m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          readinessProbe:
            exec:
              command: ["pg_isready", "-h", "127.0.0.1", "-p", "5432"]
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
          livenessProbe:
            exec:
              command: ["pg_isready", "-h", "127.0.0.1", "-p", "5432"]
            initialDelaySeconds: 30
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 6
      volumes:
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
        - name: initdb
          configMap:
            name: postgres-initdb
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/04-inventory-api.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app.kubernetes.io/name: inventory-api
    app.kubernetes.io/part-of: shop
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app.kubernetes.io/name: inventory-api
    app.kubernetes.io/part-of: shop
spec:
  replicas: 2
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: inventory-api
        app.kubernetes.io/part-of: shop
    spec:
      serviceAccountName: inventory-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: registry.example.com/shop/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_DB
            - name: DATABASE_URL
              value: "postgresql://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgres:5432/$(POSTGRES_DB)"
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: INTERNAL_API_TOKEN
            - name: DB_POOL_MIN_SIZE
              value: "2"
            - name: DB_POOL_MAX_SIZE
              value: "10"
          volumeMounts:
            - name: tmp
              mountPath: /tmp
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/05-orders-api.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app.kubernetes.io/name: orders-api
    app.kubernetes.io/part-of: shop
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
  labels:
    app.kubernetes.io/name: orders-api
    app.kubernetes.io/part-of: shop
spec:
  replicas: 2
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: orders-api
        app.kubernetes.io/part-of: shop
    spec:
      serviceAccountName: orders-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: registry.example.com/shop/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_PASSWORD
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_DB
            - name: DATABASE_URL
              value: "postgresql://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@postgres:5432/$(POSTGRES_DB)"
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: INTERNAL_API_TOKEN
            - name: INVENTORY_API_URL
              value: "http://inventory-api:8000"
            - name: DB_POOL_MIN_SIZE
              value: "2"
            - name: DB_POOL_MAX_SIZE
              value: "10"
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "5"
          volumeMounts:
            - name: tmp
              mountPath: /tmp
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/06-networkpolicy.yaml ===
```yaml
# ---------------------------------------------------------------------------
# 1. Default deny everything in the namespace (ingress + egress).
#    Every subsequent policy is purely additive.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: shop
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# ---------------------------------------------------------------------------
# 2. DNS egress is required by every pod for Service name resolution.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: shop
spec:
  podSelector: {}
  policyTypes:
    - Egress
  egress:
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
# ---------------------------------------------------------------------------
# 3. PostgreSQL accepts connections ONLY from the two application pods.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress-from-apps
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: postgres
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchExpressions:
              - key: app.kubernetes.io/name
                operator: In
                values: ["orders-api", "inventory-api"]
      ports:
        - protocol: TCP
          port: 5432
---
# ---------------------------------------------------------------------------
# 4. inventory-api accepts traffic ONLY from orders-api pods.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-ingress-from-orders
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: orders-api
      ports:
        - protocol: TCP
          port: 8000
---
# ---------------------------------------------------------------------------
# 5. orders-api accepts traffic ONLY from the ingress controller namespace.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-ingress-from-ingress-controller
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
---
# ---------------------------------------------------------------------------
# 6. orders-api egress: inventory-api:8000 and postgres:5432 only.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  policyTypes:
    - Egress
  egress:
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: inventory-api
      ports:
        - protocol: TCP
          port: 8000
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# ---------------------------------------------------------------------------
# 7. inventory-api egress: postgres:5432 only.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  policyTypes:
    - Egress
  egress:
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: README.md ===
```markdown
# shop — orders-api + inventory-api

Two FastAPI microservices backed by PostgreSQL, deployed to Kubernetes with a
strict security posture.

```
client ──▶ ingress-nginx ──▶ orders-api ──HTTP──▶ inventory-api
                                  │                    │
                                  └──────▶ postgres ◀──┘
```

## Layout

```
orders-api/          FastAPI service, Dockerfile, pinned requirements
inventory-api/       FastAPI service, Dockerfile, pinned requirements
k8s/                 Namespace, Secret template, Postgres, Deployments, NetworkPolicies
```

## Security controls implemented

| # | Control | Where |
|---|---------|-------|
| 1 | No hardcoded secrets / default passwords | `k8s/01-secret.example.yaml`, `app/config.py` (required `SecretStr` fields, no defaults) |
| 2 | Parameterised SQL only | `asyncpg` `$1..$n` binding in `app/main.py` of both services; no string interpolation anywhere |
| 3 | Pinned dependencies | `requirements.txt` (exact `==` pins); `pip-compile --generate-hashes` documented for full lockfile |
| 4 | Non-root, minimal image, HEALTHCHECK | Multi-stage `python:3.12-slim-bookworm`, venv-only runtime, `USER 10001:10001`, `HEALTHCHECK` in both Dockerfiles |
| 5 | Pod SecurityContext | `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, CPU/memory requests+limits |
| 6 | Restrictive NetworkPolicy | `k8s/06-networkpolicy.yaml` — default-deny, DNS-only egress, DB reachable only from app pods, inventory-api reachable only from orders-api |

Additional hardening beyond the brief:

* Service-to-service authentication via a shared `X-Internal-Token` compared with
  `hmac.compare_digest` (constant-time).
* `automountServiceAccountToken: false` on every ServiceAccount.
* Namespace enforces the `restricted` Pod Security Standard.
* OpenAPI/Swagger/ReDoc endpoints disabled in production.
* `httpx` client uses `trust_env=False` (ignores proxy env vars) and no redirects.
* Saga compensation: if order persistence fails, the stock reservation is released.

## Build

```bash
docker build -t registry.example.com/shop/orders-api:1.0.0    orders-api/
docker build -t registry.example.com/shop/inventory-api:1.0.0 inventory-api/
docker push registry.example.com/shop/orders-api:1.0.0
docker push registry.example.com/shop/inventory-api:1.0.0
```

## Deploy

```bash
# 1. Namespace + service accounts
kubectl apply -f k8s/00-namespace.yaml

# 2. Secrets — generate strong random values, never commit them
PG_PASS=$(openssl rand -hex 32)
API_TOKEN=$(openssl rand -hex 32)
kubectl -n shop create secret generic shop-secrets \
  --from-literal=POSTGRES_USER=shop \
  --from-literal=POSTGRES_PASSWORD="$PG_PASS" \
  --from-literal=POSTGRES_DB=shop \
  --from-literal=INTERNAL_API_TOKEN="$API_TOKEN"

# 3. Database
kubectl apply -f k8s/02-postgres-initdb-configmap.yaml
kubectl apply -f k8s/03-postgres.yaml
kubectl -n shop rollout status statefulset/postgres

# 4. Applications
kubectl apply -f k8s/04-inventory-api.yaml
kubectl apply -f k8s/05-orders-api.yaml

# 5. Network policies (apply last so pods exist for verification)
kubectl apply -f k8s/06-networkpolicy.yaml
```

## Smoke test

```bash
kubectl -n shop port-forward svc/orders-api 8000:8000 &
TOKEN=$(kubectl -n shop get secret shop-secrets -o jsonpath='{.data.INTERNAL_API_TOKEN}' | base64 -d)

curl -s -X POST http://localhost:8000/orders \
  -H "Content-Type: application/json" \
  -H "X-Internal-Token: $TOKEN" \
  -d '{"customer_id":"cust-1","sku":"SKU-001","quantity":3}'
```

## Production notes

* Replace `k8s/01-secret.example.yaml` with External Secrets Operator, Sealed
  Secrets, or Vault. Never commit real values.
* Create a least-privilege PostgreSQL role for the applications instead of
  reusing `POSTGRES_USER` (which is a superuser).
* Generate a hash-pinned lockfile (`pip-compile --generate-hashes`) and install
  with `pip install --require-hashes` for reproducible, tamper-evident builds.
* Run `trivy image` / `grype` in CI and fail the build on HIGH/CRITICAL CVEs.
* Add a `PodDisruptionBudget` and `topologySpreadConstraints` for HA.
* The `ingress-nginx` namespace label in the NetworkPolicy must match your
  actual ingress controller namespace.
```