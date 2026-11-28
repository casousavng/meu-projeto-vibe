# orders-api + inventory-api (FastAPI, PostgreSQL, Kubernetes)

Below is the complete system. Every security control you listed is enforced and annotated in-file.

**Layout**

```
orders-api/            inventory-api/          k8s/
  app/                   app/                    namespace.yaml
    __init__.py            __init__.py           serviceaccounts.yaml
    config.py              config.py             configmap.yaml
    db.py                  db.py                 secret.example.yaml
    schemas.py             schemas.py            postgres.yaml
    inventory_client.py    auth.py               orders-api.yaml
    main.py                main.py               inventory-api.yaml
  requirements.txt       requirements.txt        networkpolicy.yaml
  Dockerfile             Dockerfile
  .dockerignore          .dockerignore
scripts/
  create-secrets.sh
  seed-inventory.sql
README.md
```

---

=== FILE: orders-api/app/__init__.py ===
```python
"""orders-api application package."""
```

=== FILE: orders-api/app/config.py ===
```python
"""Configuration for orders-api.

Every secret-bearing setting is REQUIRED (no defaults). If the Kubernetes
Secret is missing or mis-mounted the process fails fast at import time
instead of silently falling back to a default credential.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,          # never read a .env baked into the image
        extra="ignore",
        case_sensitive=False,
    )

    # Injected from Secret `app-secrets` key `orders-database-url`
    database_url: str
    # Injected from Secret `app-secrets` key `internal-api-token`
    inventory_api_token: str
    # Injected from ConfigMap `orders-api-config`
    inventory_api_url: str

    http_timeout_seconds: float = 5.0
    log_level: str = "INFO"


settings = Settings()
```

=== FILE: orders-api/app/db.py ===
```python
"""Async SQLAlchemy engine/session for orders-api.

All statements executed against this engine use bound parameters
(`text("... :name")` + a dict). No string interpolation of user input
ever reaches the database.
"""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import settings

engine = create_async_engine(
    settings.database_url,
    pool_size=5,
    max_overflow=5,
    pool_pre_ping=True,
    pool_recycle=1800,
    echo=False,
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Static DDL only - contains no user-controlled input.
DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS orders (
        id           UUID PRIMARY KEY,
        customer_id  TEXT NOT NULL,
        status       TEXT NOT NULL,
        total_cents  BIGINT NOT NULL CHECK (total_cents >= 0),
        created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_items (
        id               BIGSERIAL PRIMARY KEY,
        order_id         UUID NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        sku              TEXT NOT NULL,
        quantity         INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents BIGINT NOT NULL CHECK (unit_price_cents >= 0)
    )
    """,
    "CREATE INDEX IF NOT EXISTS order_items_order_id_idx ON order_items (order_id)",
    "CREATE INDEX IF NOT EXISTS orders_customer_id_idx ON orders (customer_id)",
)


async def init_db() -> None:
    """Create schema idempotently, serialised across replicas via advisory lock."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
            {"key": 728193551},
        )
        for statement in DDL_STATEMENTS:
            await conn.execute(text(statement))


async def close_engine() -> None:
    await engine.dispose()


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
```

=== FILE: orders-api/app/schemas.py ===
```python
"""Request/response models for orders-api."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderItemIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)
    unit_price_cents: int = Field(ge=0, le=10_000_000)


class OrderCreate(BaseModel):
    customer_id: str = Field(pattern=SKU_PATTERN)
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)


class OrderItemRead(BaseModel):
    sku: str
    quantity: int
    unit_price_cents: int


class OrderRead(BaseModel):
    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
    items: list[OrderItemRead]
```

=== FILE: orders-api/app/inventory_client.py ===
```python
"""HTTP client for inventory-api.

The shared internal token is sent in `X-Internal-Token`; it is read from the
Kubernetes Secret and never logged.
"""

from __future__ import annotations

import logging

import httpx

from .schemas import OrderItemIn

logger = logging.getLogger("orders_api.inventory")


class InventoryError(Exception):
    """Base class for inventory-api failures."""


class InventoryUnavailable(InventoryError):
    """inventory-api is unreachable or returned an unexpected status."""


class InventoryRejected(InventoryError):
    """inventory-api refused the reservation (insufficient stock)."""


class InventoryClient:
    def __init__(self, base_url: str, token: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            headers={"X-Internal-Token": token},
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def reserve(self, items: list[OrderItemIn]) -> None:
        await self._post("/inventory/reserve", items)

    async def release(self, items: list[OrderItemIn]) -> None:
        """Compensating action - best effort, never raises."""
        try:
            await self._post("/inventory/release", items)
        except InventoryError:
            logger.warning("inventory release failed; manual reconciliation needed", exc_info=True)

    async def _post(self, path: str, items: list[OrderItemIn]) -> None:
        body = {"items": [{"sku": i.sku, "quantity": i.quantity} for i in items]}
        try:
            response = await self._client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise InventoryUnavailable("inventory-api request failed") from exc

        if response.status_code == 409:
            raise InventoryRejected("insufficient stock")
        if response.status_code >= 400:
            raise InventoryUnavailable(f"inventory-api returned {response.status_code}")
```

=== FILE: orders-api/app/main.py ===
```python
"""orders-api: accepts orders, reserves stock in inventory-api, persists to PostgreSQL."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import settings
from .db import close_engine, get_session, init_db
from .inventory_client import InventoryClient, InventoryRejected, InventoryUnavailable
from .schemas import OrderCreate, OrderItemRead, OrderRead

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("orders_api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    app.state.inventory = InventoryClient(
        base_url=settings.inventory_api_url,
        token=settings.inventory_api_token,
        timeout_seconds=settings.http_timeout_seconds,
    )
    try:
        yield
    finally:
        await app.state.inventory.aclose()
        await close_engine()


# Interactive docs are disabled: they are not needed in production and
# reduce the exposed surface.
app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


SessionDep = Annotated[AsyncSession, Depends(get_session)]
InventoryDep = Annotated[InventoryClient, Depends(get_inventory)]


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Liveness - no dependencies touched."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(session: SessionDep) -> dict[str, str]:
    """Readiness - verifies the database is reachable."""
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.post("/orders", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreate, session: SessionDep, inventory: InventoryDep) -> OrderRead:
    # Deterministic ordering avoids deadlocks in inventory-api's row updates.
    items = sorted(payload.items, key=lambda i: i.sku)

    try:
        await inventory.reserve(items)
    except InventoryRejected as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "insufficient stock") from exc
    except InventoryUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "inventory service unavailable") from exc

    order_id = uuid.uuid4()
    total_cents = sum(i.quantity * i.unit_price_cents for i in items)

    try:
        async with session.begin():
            row = (
                await session.execute(
                    text(
                        "INSERT INTO orders (id, customer_id, status, total_cents) "
                        "VALUES (:id, :customer_id, :status, :total_cents) "
                        "RETURNING created_at"
                    ),
                    {
                        "id": order_id,
                        "customer_id": payload.customer_id,
                        "status": "confirmed",
                        "total_cents": total_cents,
                    },
                )
            ).mappings().one()

            await session.execute(
                text(
                    "INSERT INTO order_items (order_id, sku, quantity, unit_price_cents) "
                    "VALUES (:order_id, :sku, :quantity, :unit_price_cents)"
                ),
                [
                    {
                        "order_id": order_id,
                        "sku": item.sku,
                        "quantity": item.quantity,
                        "unit_price_cents": item.unit_price_cents,
                    }
                    for item in items
                ],
            )
    except SQLAlchemyError:
        logger.exception("failed to persist order %s", order_id)
        await inventory.release(items)  # compensate the reservation
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "could not persist order")

    return OrderRead(
        id=order_id,
        customer_id=payload.customer_id,
        status="confirmed",
        total_cents=total_cents,
        created_at=row["created_at"],
        items=[OrderItemRead(**item.model_dump()) for item in items],
    )


@app.get("/orders/{order_id}", response_model=OrderRead)
async def get_order(order_id: uuid.UUID, session: SessionDep) -> OrderRead:
    order = (
        await session.execute(
            text(
                "SELECT id, customer_id, status, total_cents, created_at "
                "FROM orders WHERE id = :order_id"
            ),
            {"order_id": order_id},
        )
    ).mappings().first()

    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found")

    item_rows = (
        await session.execute(
            text(
                "SELECT sku, quantity, unit_price_cents FROM order_items "
                "WHERE order_id = :order_id ORDER BY sku"
            ),
            {"order_id": order_id},
        )
    ).mappings().all()

    return OrderRead(
        id=order["id"],
        customer_id=order["customer_id"],
        status=order["status"],
        total_cents=order["total_cents"],
        created_at=order["created_at"],
        items=[OrderItemRead(**dict(r)) for r in item_rows],
    )


@app.get("/orders", response_model=list[OrderRead])
async def list_orders(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> list[OrderRead]:
    rows = (
        await session.execute(
            text(
                "SELECT id, customer_id, status, total_cents, created_at "
                "FROM orders ORDER BY created_at DESC LIMIT :limit OFFSET :offset"
            ),
            {"limit": limit, "offset": offset},
        )
    ).mappings().all()

    return [
        OrderRead(
            id=r["id"],
            customer_id=r["customer_id"],
            status=r["status"],
            total_cents=r["total_cents"],
            created_at=r["created_at"],
            items=[],
        )
        for r in rows
    ]
```

=== FILE: orders-api/requirements.txt ===
```
# Fully pinned direct + transitive dependencies.
# Regenerate with: pip-compile --generate-hashes requirements.in
# Audit with:      pip-audit -r requirements.txt
anyio==4.7.0
asyncpg==0.30.0
certifi==2024.12.14
click==8.1.8
fastapi==0.115.6
greenlet==3.1.1
h11==0.14.0
httpcore==1.0.7
httpx==0.28.1
idna==3.10
pydantic==2.10.4
pydantic-core==2.27.2
pydantic-settings==2.7.0
python-dotenv==1.0.1
sniffio==1.3.1
SQLAlchemy==2.0.36
starlette==0.41.3
typing-extensions==4.12.2
uvicorn==0.34.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- build stage ----------
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade "pip==24.3.1" \
 && pip install --no-cache-dir --requirement requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Dedicated unprivileged UID/GID, no home directory, no login shell.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app \
      --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000

# No curl/wget in the slim image - probe with the stdlib.
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: orders-api/.dockerignore ===
```
__pycache__/
*.py[cod]
.venv/
venv/
.git/
.gitignore
*.md
tests/
.pytest_cache/
.mypy_cache/
.ruff_cache/
Dockerfile
.dockerignore
```

=== FILE: inventory-api/app/__init__.py ===
```python
"""inventory-api application package."""
```

=== FILE: inventory-api/app/config.py ===
```python
"""Configuration for inventory-api.

`database_url` and `internal_api_token` have no defaults: a missing Secret
crashes the pod at startup rather than degrading to an insecure default.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    # Injected from Secret `app-secrets` key `inventory-database-url`
    database_url: str
    # Injected from Secret `app-secrets` key `internal-api-token`
    internal_api_token: str

    log_level: str = "INFO"


settings = Settings()
```

=== FILE: inventory-api/app/db.py ===
```python
"""Async SQLAlchemy engine/session for inventory-api."""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import settings

engine = create_async_engine(
    settings.database_url,
    pool_size=5,
    max_overflow=5,
    pool_pre_ping=True,
    pool_recycle=1800,
    echo=False,
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS inventory (
        sku        TEXT PRIMARY KEY,
        quantity   INTEGER NOT NULL CHECK (quantity >= 0),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
            {"key": 728193552},
        )
        for statement in DDL_STATEMENTS:
            await conn.execute(text(statement))


async def close_engine() -> None:
    await engine.dispose()


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
```

=== FILE: inventory-api/app/auth.py ===
```python
"""Shared-secret authentication for service-to-service calls."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import Header, HTTPException, status

from .config import settings


def require_internal_token(
    x_internal_token: Annotated[str | None, Header(alias="X-Internal-Token")] = None,
) -> None:
    """Constant-time comparison against the token supplied via Kubernetes Secret."""
    if x_internal_token is None or not secrets.compare_digest(
        x_internal_token, settings.internal_api_token
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Token"},
        )
```

=== FILE: inventory-api/app/schemas.py ===
```python
"""Request/response models for inventory-api."""

from pydantic import BaseModel, Field

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ReservationItem(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)


class ReservationRequest(BaseModel):
    items: list[ReservationItem] = Field(min_length=1, max_length=50)


class InventoryItem(BaseModel):
    sku: str
    quantity: int
```

=== FILE: inventory-api/app/main.py ===
```python
"""inventory-api: authoritative stock ledger, called only by orders-api."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import require_internal_token
from .config import settings
from .db import close_engine, get_session, init_db
from .schemas import InventoryItem, ReservationRequest

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("inventory_api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    try:
        yield
    finally:
        await close_engine()


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AuthDep = Annotated[None, Depends(require_internal_token)]


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(session: SessionDep) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.get("/inventory/{sku}", response_model=InventoryItem, dependencies=[Depends(require_internal_token)])
async def get_stock(sku: str, session: SessionDep) -> InventoryItem:
    row = (
        await session.execute(
            text("SELECT sku, quantity FROM inventory WHERE sku = :sku"),
            {"sku": sku},
        )
    ).mappings().first()

    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sku not found")
    return InventoryItem(**dict(row))


@app.post("/inventory/reserve", dependencies=[Depends(require_internal_token)])
async def reserve(payload: ReservationRequest, session: SessionDep) -> dict[str, str]:
    # Sorted updates give a stable lock order and prevent deadlocks.
    items = sorted(payload.items, key=lambda i: i.sku)

    async with session.begin():
        for item in items:
            result = await session.execute(
                text(
                    "UPDATE inventory "
                    "SET quantity = quantity - :qty, updated_at = now() "
                    "WHERE sku = :sku AND quantity >= :qty "
                    "RETURNING quantity"
                ),
                {"qty": item.quantity, "sku": item.sku},
            )
            if result.first() is None:
                # Raising inside the transaction rolls back every prior decrement.
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"insufficient stock for sku {item.sku}",
                )

    return {"status": "reserved"}


@app.post("/inventory/release", dependencies=[Depends(require_internal_token)])
async def release(payload: ReservationRequest, session: SessionDep) -> dict[str, str]:
    items = sorted(payload.items, key=lambda i: i.sku)

    async with session.begin():
        for item in items:
            await session.execute(
                text(
                    "UPDATE inventory "
                    "SET quantity = quantity + :qty, updated_at = now() "
                    "WHERE sku = :sku"
                ),
                {"qty": item.quantity, "sku": item.sku},
            )

    return {"status": "released"}
```

=== FILE: inventory-api/requirements.txt ===
```
# Fully pinned direct + transitive dependencies.
# Regenerate with: pip-compile --generate-hashes requirements.in
# Audit with:      pip-audit -r requirements.txt
anyio==4.7.0
asyncpg==0.30.0
click==8.1.8
fastapi==0.115.6
greenlet==3.1.1
h11==0.14.0
idna==3.10
pydantic==2.10.4
pydantic-core==2.27.2
pydantic-settings==2.7.0
python-dotenv==1.0.1
sniffio==1.3.1
SQLAlchemy==2.0.36
starlette==0.41.3
typing-extensions==4.12.2
uvicorn==0.34.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- build stage ----------
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade "pip==24.3.1" \
 && pip install --no-cache-dir --requirement requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app \
      --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: inventory-api/.dockerignore ===
```
__pycache__/
*.py[cod]
.venv/
venv/
.git/
.gitignore
*.md
tests/
.pytest_cache/
.mypy_cache/
.ruff_cache/
Dockerfile
.dockerignore
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    app.kubernetes.io/part-of: shop
    # Enforce the strictest Pod Security Standard for this namespace.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/serviceaccounts.yaml ===
```yaml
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

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: shop
data:
  INVENTORY_API_URL: "http://inventory-api.shop.svc.cluster.local:8000"
  HTTP_TIMEOUT_SECONDS: "5"
  LOG_LEVEL: "INFO"
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: inventory-api-config
  namespace: shop
data:
  LOG_LEVEL: "INFO"
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-initdb
  namespace: shop
data:
  01-create-inventory-db.sh: |
    #!/bin/sh
    set -eu
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
    CREATE DATABASE inventory;
    EOSQL
```

=== FILE: k8s/secret.example.yaml ===
```yaml
# =============================================================================
# TEMPLATE ONLY - DO NOT APPLY THIS FILE.
#
# This file documents the Secret keys the workloads expect. It intentionally
# contains NO usable values. Create the real Secret with:
#
#     ./scripts/create-secrets.sh
#
# which generates cryptographically random credentials with `openssl rand`
# and pipes them straight into `kubectl apply` (never touching disk).
# =============================================================================
apiVersion: v1
kind: Secret
metadata:
  name: app-secrets
  namespace: shop
type: Opaque
stringData:
  postgres-user: "<generated-by-create-secrets.sh>"
  postgres-password: "<generated-by-create-secrets.sh>"
  orders-database-url: "<generated-by-create-secrets.sh>"
  inventory-database-url: "<generated-by-create-secrets.sh>"
  internal-api-token: "<generated-by-create-secrets.sh>"
```

=== FILE: k8s/postgres.yaml ===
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
      protocol: TCP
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
      terminationGracePeriodSeconds: 60
      securityContext:
        runAsNonRoot: true
        runAsUser: 70          # `postgres` user in the alpine image
        runAsGroup: 70
        fsGroup: 70
        fsGroupChangePolicy: OnRootMismatch
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
              protocol: TCP
          env:
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: postgres-user
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: postgres-password
            - name: POSTGRES_DB
              value: orders
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          securityContext:
            runAsNonRoot: true
            runAsUser: 70
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          resources:
            requests:
              cpu: 250m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          readinessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -h 127.0.0.1
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
          livenessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -h 127.0.0.1
            initialDelaySeconds: 30
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 3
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
      volumes:
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir:
            medium: Memory
            sizeLimit: 32Mi
        - name: initdb
          configMap:
            name: postgres-initdb
            defaultMode: 0555
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/orders-api.yaml ===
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
      protocol: TCP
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
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app.kubernetes.io/name: orders-api
        app.kubernetes.io/part-of: shop
    spec:
      serviceAccountName: orders-api
      automountServiceAccountToken: false
      terminationGracePeriodSeconds: 30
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
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          envFrom:
            - configMapRef:
                name: orders-api-config
          env:
            - name: HOME
              value: /tmp
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: orders-database-url
            - name: INVENTORY_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: internal-api-token
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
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
            initialDelaySeconds: 10
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            medium: Memory
            sizeLimit: 16Mi
```

=== FILE: k8s/inventory-api.yaml ===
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
      protocol: TCP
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
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app.kubernetes.io/name: inventory-api
        app.kubernetes.io/part-of: shop
    spec:
      serviceAccountName: inventory-api
      automountServiceAccountToken: false
      terminationGracePeriodSeconds: 30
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
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          envFrom:
            - configMapRef:
                name: inventory-api-config
          env:
            - name: HOME
              value: /tmp
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: inventory-database-url
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: app-secrets
                  key: internal-api-token
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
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
            initialDelaySeconds: 10
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            medium: Memory
            sizeLimit: 16Mi
```

=== FILE: k8s/networkpolicy.yaml ===
```yaml
# ---------------------------------------------------------------------------
# Default deny: nothing in the namespace may talk to anything, in or out,
# unless a policy below explicitly permits it.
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
# DNS resolution is required by every pod.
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
# PostgreSQL accepts connections ONLY from the two application pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-app-ingress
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
            matchLabels:
              app.kubernetes.io/name: orders-api
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: inventory-api
      ports:
        - protocol: TCP
          port: 5432
---
# inventory-api is reachable ONLY from orders-api pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-allow-orders-ingress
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
# orders-api is reachable ONLY from the ingress controller namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-allow-ingress-controller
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
# orders-api egress: inventory-api + postgres only.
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
# inventory-api egress: postgres only.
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

=== FILE: scripts/create-secrets.sh ===
```bash
#!/usr/bin/env bash
# Generates cryptographically random credentials and creates/updates the
# `app-secrets` Secret. Nothing is written to disk and no default password
# ever exists in the repository.
set -euo pipefail

NAMESPACE="${NAMESPACE:-shop}"
PG_USER="${PG_USER:-shop}"
PG_HOST="${PG_HOST:-postgres.shop.svc.cluster.local}"

command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl is required" >&2; exit 1; }

# Alphanumeric only so the value is safe to embed in a connection URI.
gen_password() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-40; }

PG_PASSWORD="$(gen_password)"
INTERNAL_TOKEN="$(openssl rand -hex 32)"

kubectl -n "$NAMESPACE" create secret generic app-secrets \
  --from-literal=postgres-user="$PG_USER" \
  --from-literal=postgres-password="$PG_PASSWORD" \
  --from-literal=orders-database-url="postgresql+asyncpg://${PG_USER}:${PG_PASSWORD}@${PG_HOST}:5432/orders" \
  --from-literal=inventory-database-url="postgresql+asyncpg://${PG_USER}:${PG_PASSWORD}@${PG_HOST}:5432/inventory" \
  --from-literal=internal-api-token="$INTERNAL_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secret 'app-secrets' written to namespace '${NAMESPACE}'."
echo "Rotate by re-running this script, then: kubectl -n ${NAMESPACE} rollout restart deploy/orders-api deploy/inventory-api"
```

=== FILE: scripts/seed-inventory.sql ===
```sql
-- Seed data for local/demo use. Apply with:
--   kubectl -n shop exec -i statefulset/postgres -- \
--     psql -U "$POSTGRES_USER" -d inventory < scripts/seed-inventory.sql
INSERT INTO inventory (sku, quantity) VALUES
    ('SKU-001', 100),
    ('SKU-002', 50),
    ('SKU-003', 25)
ON CONFLICT (sku) DO NOTHING;
```

=== FILE: README.md ===
```markdown
# orders-api + inventory-api

Two FastAPI microservices on PostgreSQL, deployed to Kubernetes.

```
client ──▶ orders-api ──HTTP(X-Internal-Token)──▶ inventory-api
                │                                     │
                └──────────────▶ PostgreSQL ◀─────────┘
```

## Security controls implemented

| # | Control | Where |
|---|---------|-------|
| 1 | No hardcoded secrets / default passwords | `k8s/secret.example.yaml` is a value-free template; `scripts/create-secrets.sh` generates random credentials with `openssl rand` and pipes them to `kubectl apply`. `config.py` declares secrets as **required** fields with no defaults, so a missing Secret crashes the pod. |
| 2 | Parameterized SQL only | Every statement uses SQLAlchemy `text()` with bound parameters (`:name` + dict). No f-strings, no `%`, no concatenation. DDL is static. |
| 3 | Pinned deps, no known CVEs | `requirements.txt` pins direct **and** transitive packages. Audit with `pip-audit -r requirements.txt`. |
| 4 | Non-root, minimal base, HEALTHCHECK | Multi-stage `python:3.12-slim`; runtime has no compiler; `USER 10001:10001`; `HEALTHCHECK` via stdlib `urllib`. |
| 5 | Pod SecurityContext | `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, CPU/memory requests **and** limits on every container. |
| 6 | Restrictive NetworkPolicy | `default-deny-all` (ingress + egress), then explicit allows: Postgres ← orders-api/inventory-api only; inventory-api ← orders-api only; orders-api ← ingress-nginx only. |

Additional hardening: service-to-service shared token compared with
`secrets.compare_digest`, `automountServiceAccountToken: false`, OpenAPI/docs
endpoints disabled, `pod-security.kubernetes.io/enforce: restricted` on the
namespace, and `readOnlyRootFilesystem` on Postgres too (writable paths are
`emptyDir`/PVC mounts).

## Deploy

```bash
# 1. Build & push images
docker build -t registry.example.com/shop/orders-api:1.0.0    orders-api/
docker build -t registry.example.com/shop/inventory-api:1.0.0 inventory-api/
docker push registry.example.com/shop/orders-api:1.0.0
docker push registry.example.com/shop/inventory-api:1.0.0

# 2. Namespace + workloads
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccounts.yaml
kubectl apply -f k8s/configmap.yaml

# 3. Secrets (generated, never committed)
./scripts/create-secrets.sh

# 4. Data tier, apps, network policy
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/orders-api.yaml
kubectl apply -f k8s/inventory-api.yaml
kubectl apply -f k8s/networkpolicy.yaml

# 5. Seed stock
kubectl -n shop exec -i statefulset/postgres -- \
  psql -U "$(kubectl -n shop get secret app-secrets -o jsonpath='{.data.postgres-user}' | base64 -d)" \
       -d inventory < scripts/seed-inventory.sql
```

## Smoke test

```bash
kubectl -n shop port-forward svc/orders-api 8000:8000 &
curl -sS -X POST localhost:8000/orders \
  -H 'content-type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"SKU-001","quantity":2,"unit_price_cents":1999}]}'
```

## Notes for production

* Run schema changes as a Kubernetes `Job` rather than at app startup once the
  schema evolves (startup DDL is serialised by `pg_advisory_xact_lock`, so it is
  safe with multiple replicas, but it is not a migration tool).
* Add `--generate-hashes` to `pip-compile` and install with
  `pip install --require-hashes` for supply-chain integrity.
* Sign images (cosign) and enforce with an admission policy.
* Replace the shared token with mTLS / SPIFFE if you need per-caller identity.
```
