# Two-Service FastAPI + PostgreSQL System (Hardened)

Below is a complete, security-hardened implementation. Every file is delimited with `=== FILE: <relative_path> ===`.

---

=== FILE: README.md ===

```markdown
# Orders / Inventory — hardened FastAPI + PostgreSQL reference system

Two independently deployable services:

* `orders-api` — accepts orders, calls `inventory-api` over HTTP to reserve stock,
  then persists the order in PostgreSQL (database `orders`).
* `inventory-api` — owns stock and reservations (database `inventory`).

## Layout

```
orders-api/        FastAPI service (Dockerfile, requirements.txt, app/)
inventory-api/     FastAPI service (Dockerfile, requirements.txt, app/)
postgres/          Non-root PostgreSQL image (Dockerfile)
k8s/               Namespace, ConfigMaps, Secrets script, Deployments,
                   StatefulSet, Services, NetworkPolicies
```

## 1. Build images

```bash
docker build -t ghcr.io/your-org/orders-api:1.0.0    ./orders-api
docker build -t ghcr.io/your-org/inventory-api:1.0.0 ./inventory-api
docker build -t ghcr.io/your-org/postgres:16.6-nonroot ./postgres
docker push  # or: kind load docker-image ... / minikube image load ...
```

## 2. Create secrets (never commit real values)

```bash
kubectl create namespace orders-system
./k8s/create-secrets.sh          # generates random DB password + internal token
```

The script creates three Secrets: `postgres-credentials`, `orders-api-secrets`,
`inventory-api-secrets`. Nothing sensitive is stored in the manifests.

## 3. Apply

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/postgres-config.yaml
kubectl apply -f k8s/postgres-initdb.yaml
kubectl apply -f k8s/postgres-statefulset.yaml
kubectl apply -f k8s/postgres-service.yaml
kubectl apply -f k8s/orders-api-config.yaml
kubectl apply -f k8s/inventory-api-config.yaml
kubectl apply -f k8s/orders-api-deployment.yaml
kubectl apply -f k8s/inventory-api-deployment.yaml
kubectl apply -f k8s/orders-api-service.yaml
kubectl apply -f k8s/inventory-api-service.yaml
kubectl apply -f k8s/networkpolicy.yaml     # apply LAST (default-deny)
```

## 4. Smoke test

```bash
kubectl -n orders-system run curl --rm -it --image=curlimages/curl:8.11.1 --restart=Never -- \
  curl -s -X POST http://orders-api:8000/orders \
       -H 'content-type: application/json' \
       -d '{"customer_id":"cust-1","items":[{"sku":"SKU-001","quantity":2}]}'
```

## Security notes

* All SQL uses `%s` placeholders — no string interpolation of user input.
* Pods run as UID/GID 10001, non-root, read-only root filesystem, `capabilities: drop ALL`,
  `allowPrivilegeEscalation: false`, `seccompProfile: RuntimeDefault`.
* `NetworkPolicy` default-deny + explicit allow-list (DB only from app pods,
  inventory only from orders-api, orders-api only from the ingress controller).
* Service-to-service calls require a shared bearer token (`INTERNAL_API_TOKEN`) in
  addition to network policy (defence in depth).
* Dependencies are pinned exactly; run `pip-audit -r requirements.txt` in CI.
* The `app` role is demoted to non-superuser at the end of DB init.
```

---

=== FILE: orders-api/requirements.txt ===

```text
# Pinned exactly (no ranges). Verify in CI with:
#   pip install pip-audit && pip-audit -r requirements.txt
fastapi==0.115.6
uvicorn==0.34.0
pydantic==2.10.4
pydantic-settings==2.7.0
psycopg[binary,pool]==3.2.3
httpx==0.28.1
```

---

=== FILE: orders-api/Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- builder ----------
FROM python:3.12.8-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/python -m pip install --no-cache-dir pip==24.3.1 \
 && /opt/venv/bin/python -m pip install --no-cache-dir -r requirements.txt

# ---------- runtime ----------
FROM python:3.12.8-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Fixed, non-privileged UID/GID so Kubernetes can pin runAsUser/runAsGroup/fsGroup.
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-server-header", \
     "--no-date-header"]
```

---

=== FILE: orders-api/.dockerignore ===

```text
**/__pycache__
**/*.pyc
**/*.pyo
.git
.venv
.pytest_cache
```

---

=== FILE: orders-api/app/__init__.py ===

```python
"""orders-api application package."""
```

---

=== FILE: orders-api/app/config.py ===

```python
"""Environment-driven configuration. No defaults for secrets."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,  # never read a .env file inside the container
    )

    # Injected from a Kubernetes Secret -> environment variable.
    database_url: str = Field(..., min_length=10)
    internal_api_token: str = Field(..., min_length=16)

    # Non-sensitive, injected from a ConfigMap.
    inventory_api_url: str = Field(...)
    http_timeout_seconds: float = Field(2.0, gt=0.0, le=30.0)
    db_pool_min_size: int = Field(1, ge=0, le=20)
    db_pool_max_size: int = Field(10, ge=1, le=50)
    log_level: str = Field("INFO")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Fail fast at startup if any required environment variable is missing."""
    return Settings()  # type: ignore[call-arg]
```

---

=== FILE: orders-api/app/schemas.py ===

```python
"""Pydantic request/response models (strict, no extra fields)."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"


class OrderItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku: Annotated[str, Field(pattern=SKU_PATTERN)]
    quantity: Annotated[int, Field(ge=1, le=1000)]


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    customer_id: Annotated[str, Field(min_length=1, max_length=128)]
    items: Annotated[list[OrderItemIn], Field(min_length=1, max_length=100)]

    @field_validator("items")
    @classmethod
    def _no_duplicate_skus(cls, value: list[OrderItemIn]) -> list[OrderItemIn]:
        skus = [item.sku for item in value]
        if len(skus) != len(set(skus)):
            raise ValueError("items must not contain duplicate sku values")
        return value


class OrderItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    quantity: int
    unit_price_cents: int


class OrderRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
    items: list[OrderItemRead]


class OrderSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    customer_id: str
    status: str
    total_cents: int
    created_at: datetime
```

---

=== FILE: orders-api/app/clients/__init__.py ===

```python
"""HTTP clients for downstream services."""
```

---

=== FILE: orders-api/app/clients/inventory.py ===

```python
"""Typed HTTP client for inventory-api (internal service-to-service call)."""

import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


class InventoryError(RuntimeError):
    """Base class for inventory failures."""


class InsufficientStock(InventoryError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InventoryUnavailable(InventoryError):
    """Inventory could not be reached or rejected our credentials."""


@dataclass(frozen=True)
class ReservedItem:
    sku: str
    quantity: int
    unit_price_cents: int


@dataclass(frozen=True)
class Reservation:
    id: str
    total_cents: int
    items: tuple[ReservedItem, ...]


class InventoryClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str, token: str) -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._auth = {"Authorization": f"Bearer {token}"}

    async def reserve(self, items: list[dict[str, object]]) -> Reservation:
        # Path is a constant; only the JSON body is dynamic.
        url = f"{self._base_url}/internal/reservations"
        try:
            response = await self._http.post(url, json={"items": items}, headers=self._auth)
        except httpx.HTTPError as exc:  # timeouts, DNS, connection refused
            raise InventoryUnavailable("inventory-api unreachable") from exc

        if response.status_code == httpx.codes.CONFLICT:
            detail = "insufficient stock"
            try:
                detail = str(response.json().get("detail", detail))
            except ValueError:
                pass
            raise InsufficientStock(detail)

        if response.status_code in (
            httpx.codes.UNAUTHORIZED,
            httpx.codes.FORBIDDEN,
        ):
            raise InventoryUnavailable("inventory-api rejected internal credentials")

        if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise InventoryUnavailable(
                f"inventory-api returned {response.status_code}"
            )

        response.raise_for_status()
        payload = response.json()
        return Reservation(
            id=str(payload["reservation_id"]),
            total_cents=int(payload["total_cents"]),
            items=tuple(
                ReservedItem(
                    sku=str(item["sku"]),
                    quantity=int(item["quantity"]),
                    unit_price_cents=int(item["unit_price_cents"]),
                )
                for item in payload["items"]
            ),
        )

    async def release(self, reservation_id: str) -> None:
        """Best-effort compensation; never raises."""
        url = f"{self._base_url}/internal/reservations/{reservation_id}"
        try:
            response = await self._http.delete(url, headers=self._auth)
        except httpx.HTTPError:
            logger.warning("could not release reservation %s", reservation_id)
            return
        if response.status_code not in (
            httpx.codes.NO_CONTENT,
            httpx.codes.NOT_FOUND,
        ):
            logger.warning(
                "release of reservation %s returned %s",
                reservation_id,
                response.status_code,
            )
```

---

=== FILE: orders-api/app/routers/__init__.py ===

```python
"""API routers."""
```

---

=== FILE: orders-api/app/routers/orders.py ===

```python
"""Order endpoints. Every SQL statement is parameterized."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg_pool import AsyncConnectionPool

from ..clients.inventory import (
    InsufficientStock,
    InventoryClient,
    InventoryUnavailable,
)
from ..schemas import OrderCreate, OrderItemRead, OrderRead, OrderSummary

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/orders", tags=["orders"])

_SELECT_ORDER = (
    "SELECT id, customer_id, status, total_cents, created_at "
    "FROM orders WHERE id = %s"
)
_SELECT_ITEMS = (
    "SELECT sku, quantity, unit_price_cents FROM order_items "
    "WHERE order_id = %s ORDER BY sku"
)


def get_pool(request: Request) -> AsyncConnectionPool:
    return request.app.state.db


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


@router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    inventory: Annotated[InventoryClient, Depends(get_inventory)],
) -> OrderRead:
    order_id = uuid.uuid4()
    reservation_id: str | None = None

    try:
        # 1) Reserve stock in inventory-api (HTTP, bearer-token protected).
        reservation = await inventory.reserve(
            [{"sku": item.sku, "quantity": item.quantity} for item in payload.items]
        )
        reservation_id = reservation.id

        # 2) Persist the order + line items atomically.
        async with pool.connection() as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO orders (id, customer_id, status, total_cents) "
                    "VALUES (%s, %s, %s, %s)",
                    (order_id, payload.customer_id, "created", reservation.total_cents),
                )
                for item in reservation.items:
                    await conn.execute(
                        "INSERT INTO order_items "
                        "(order_id, sku, quantity, unit_price_cents) "
                        "VALUES (%s, %s, %s, %s)",
                        (
                            order_id,
                            item.sku,
                            item.quantity,
                            item.unit_price_cents,
                        ),
                    )
                row = await (
                    await conn.execute(_SELECT_ORDER, (order_id,))
                ).fetchone()

        if row is None:  # pragma: no cover - defensive
            raise RuntimeError("order vanished after insert")

        return OrderRead(
            id=row["id"],
            customer_id=row["customer_id"],
            status=row["status"],
            total_cents=row["total_cents"],
            created_at=row["created_at"],
            items=[
                OrderItemRead(
                    sku=item.sku,
                    quantity=item.quantity,
                    unit_price_cents=item.unit_price_cents,
                )
                for item in reservation.items
            ],
        )

    except InsufficientStock as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=exc.message
        ) from exc
    except InventoryUnavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="inventory service unavailable",
        ) from None
    except Exception:
        logger.exception("order creation failed for order %s", order_id)
        if reservation_id is not None:
            # Compensating action: give the stock back.
            await inventory.release(reservation_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="internal server error",
        ) from None


@router.get("", response_model=list[OrderSummary])
async def list_orders(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> list[OrderSummary]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT id, customer_id, status, total_cents, created_at "
                "FROM orders ORDER BY created_at DESC LIMIT %s OFFSET %s",
                (limit, offset),
            )
        ).fetchall()
    return [OrderSummary(**row) for row in rows]


@router.get("/{order_id}", response_model=OrderRead)
async def get_order(
    order_id: uuid.UUID,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
) -> OrderRead:
    async with pool.connection() as conn:
        row = await (await conn.execute(_SELECT_ORDER, (order_id,))).fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="order not found"
            )
        item_rows = await (
            await conn.execute(_SELECT_ITEMS, (order_id,))
        ).fetchall()

    return OrderRead(
        id=row["id"],
        customer_id=row["customer_id"],
        status=row["status"],
        total_cents=row["total_cents"],
        created_at=row["created_at"],
        items=[OrderItemRead(**item) for item in item_rows],
    )
```

---

=== FILE: orders-api/app/main.py ===

```python
"""orders-api entrypoint."""

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .clients.inventory import InventoryClient
from .config import get_settings
from .routers import orders

logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    pool = AsyncConnectionPool(
        conninfo=settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        kwargs={"row_factory": dict_row, "autocommit": False},
        open=False,
    )
    await pool.open(wait=True, timeout=10.0)

    http = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.http_timeout_seconds),
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )

    app.state.db = pool
    app.state.inventory = InventoryClient(
        http, settings.inventory_api_url, settings.internal_api_token
    )

    try:
        yield
    finally:
        await http.aclose()
        await pool.close()


app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,      # no public API schema
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'")
    return response


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error: %s", exc)
    return JSONResponse(
        status_code=500, content={"detail": "internal server error"}
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Liveness: process is up. Never touches dependencies."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    """Readiness: database reachable."""
    pool: AsyncConnectionPool = request.app.state.db
    try:
        async with pool.connection() as conn:
            await conn.execute("SELECT 1")
    except Exception:
        logger.exception("readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(status_code=200, content={"status": "ready"})


app.include_router(orders.router)
```

---

=== FILE: inventory-api/requirements.txt ===

```text
# Pinned exactly (no ranges). Verify in CI with:
#   pip install pip-audit && pip-audit -r requirements.txt
fastapi==0.115.6
uvicorn==0.34.0
pydantic==2.10.4
pydantic-settings==2.7.0
psycopg[binary,pool]==3.2.3
```

---

=== FILE: inventory-api/Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- builder ----------
FROM python:3.12.8-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/python -m pip install --no-cache-dir pip==24.3.1 \
 && /opt/venv/bin/python -m pip install --no-cache-dir -r requirements.txt

# ---------- runtime ----------
FROM python:3.12.8-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-server-header", \
     "--no-date-header"]
```

---

=== FILE: inventory-api/.dockerignore ===

```text
**/__pycache__
**/*.pyc
**/*.pyo
.git
.venv
.pytest_cache
```

---

=== FILE: inventory-api/app/__init__.py ===

```python
"""inventory-api application package."""
```

---

=== FILE: inventory-api/app/config.py ===

```python
"""Environment-driven configuration. No defaults for secrets."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,
    )

    # Injected from a Kubernetes Secret -> environment variable.
    database_url: str = Field(..., min_length=10)
    internal_api_token: str = Field(..., min_length=16)

    db_pool_min_size: int = Field(1, ge=0, le=20)
    db_pool_max_size: int = Field(10, ge=1, le=50)
    log_level: str = Field("INFO")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
```

---

=== FILE: inventory-api/app/schemas.py ===

```python
"""Pydantic request/response models (strict, no extra fields)."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"


class ReservationItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku: Annotated[str, Field(pattern=SKU_PATTERN)]
    quantity: Annotated[int, Field(ge=1, le=1000)]


class ReservationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    items: Annotated[list[ReservationItemIn], Field(min_length=1, max_length=100)]

    @field_validator("items")
    @classmethod
    def _no_duplicate_skus(
        cls, value: list[ReservationItemIn]
    ) -> list[ReservationItemIn]:
        skus = [item.sku for item in value]
        if len(skus) != len(set(skus)):
            raise ValueError("items must not contain duplicate sku values")
        return value


class ReservationItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    quantity: int
    unit_price_cents: int


class ReservationRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reservation_id: UUID
    total_cents: int
    items: list[ReservationItemRead]


class ItemRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str
    name: str
    unit_price_cents: int
    stock: int
    reserved: int
```

---

=== FILE: inventory-api/app/routers/__init__.py ===

```python
"""API routers."""
```

---

=== FILE: inventory-api/app/routers/internal.py ===

```python
"""Internal (service-to-service) endpoints. Bearer token + parameterized SQL."""

import hmac
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from psycopg_pool import AsyncConnectionPool

from ..config import get_settings
from ..schemas import (
    ItemRead,
    ReservationCreate,
    ReservationItemRead,
    ReservationRead,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal", tags=["internal"])


def require_internal_token(request: Request) -> None:
    """Constant-time comparison of the shared internal bearer token."""
    settings = get_settings()
    header = request.headers.get("authorization", "")
    scheme, _, provided = header.partition(" ")

    provided_bytes = provided.encode("utf-8", errors="ignore")
    expected_bytes = settings.internal_api_token.encode("utf-8")

    if scheme.lower() != "bearer" or not hmac.compare_digest(
        provided_bytes, expected_bytes
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid internal credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_pool(request: Request) -> AsyncConnectionPool:
    return request.app.state.db


@router.post(
    "/reservations",
    response_model=ReservationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_internal_token)],
)
async def create_reservation(
    payload: ReservationCreate,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
) -> ReservationRead:
    reservation_id = uuid.uuid4()

    async with pool.connection() as conn:
        async with conn.transaction():
            # Lock every requested row first so concurrent reservations
            # cannot oversell. All statements are parameterized.
            locked: list[tuple[dict, int]] = []
            for item in payload.items:
                row = await (
                    await conn.execute(
                        "SELECT sku, stock, reserved, unit_price_cents "
                        "FROM items WHERE sku = %s FOR UPDATE",
                        (item.sku,),
                    )
                ).fetchone()

                if row is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"unknown sku: {item.sku}",
                    )

                available = int(row["stock"]) - int(row["reserved"])
                if available < item.quantity:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"insufficient stock for sku {item.sku}: "
                            f"requested {item.quantity}, available {available}"
                        ),
                    )
                locked.append((row, item.quantity))

            await conn.execute(
                "INSERT INTO reservations (id, status) VALUES (%s, %s)",
                (reservation_id, "active"),
            )

            total_cents = 0
            response_items: list[ReservationItemRead] = []
            for row, quantity in locked:
                unit_price = int(row["unit_price_cents"])
                await conn.execute(
                    "INSERT INTO reservation_items "
                    "(reservation_id, sku, quantity, unit_price_cents) "
                    "VALUES (%s, %s, %s, %s)",
                    (reservation_id, row["sku"], quantity, unit_price),
                )
                await conn.execute(
                    "UPDATE items SET reserved = reserved + %s WHERE sku = %s",
                    (quantity, row["sku"]),
                )
                total_cents += unit_price * quantity
                response_items.append(
                    ReservationItemRead(
                        sku=row["sku"],
                        quantity=quantity,
                        unit_price_cents=unit_price,
                    )
                )

    return ReservationRead(
        reservation_id=reservation_id,
        total_cents=total_cents,
        items=response_items,
    )


@router.delete(
    "/reservations/{reservation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_internal_token)],
)
async def release_reservation(
    reservation_id: uuid.UUID,
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
) -> None:
    """Idempotent: releasing an already-released reservation is a no-op."""
    async with pool.connection() as conn:
        async with conn.transaction():
            reservation = await (
                await conn.execute(
                    "SELECT status FROM reservations WHERE id = %s FOR UPDATE",
                    (reservation_id,),
                )
            ).fetchone()

            if reservation is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="reservation not found",
                )

            if reservation["status"] != "active":
                return

            items = await (
                await conn.execute(
                    "SELECT sku, quantity FROM reservation_items "
                    "WHERE reservation_id = %s",
                    (reservation_id,),
                )
            ).fetchall()

            for item in items:
                await conn.execute(
                    "UPDATE items SET reserved = reserved - %s "
                    "WHERE sku = %s AND reserved >= %s",
                    (item["quantity"], item["sku"], item["quantity"]),
                )

            await conn.execute(
                "UPDATE reservations SET status = %s WHERE id = %s",
                ("released", reservation_id),
            )


@router.get(
    "/items",
    response_model=list[ItemRead],
    dependencies=[Depends(require_internal_token)],
)
async def list_items(
    pool: Annotated[AsyncConnectionPool, Depends(get_pool)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> list[ItemRead]:
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT sku, name, unit_price_cents, stock, reserved "
                "FROM items ORDER BY sku LIMIT %s OFFSET %s",
                (limit, offset),
            )
        ).fetchall()
    return [ItemRead(**row) for row in rows]
```

---

=== FILE: inventory-api/app/main.py ===

```python
"""inventory-api entrypoint."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import get_settings
from .routers import internal

logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    pool = AsyncConnectionPool(
        conninfo=settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        kwargs={"row_factory": dict_row, "autocommit": False},
        open=False,
    )
    await pool.open(wait=True, timeout=10.0)
    app.state.db = pool

    try:
        yield
    finally:
        await pool.close()


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'")
    return response


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error: %s", exc)
    return JSONResponse(
        status_code=500, content={"detail": "internal server error"}
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    pool: AsyncConnectionPool = request.app.state.db
    try:
        async with pool.connection() as conn:
            await conn.execute("SELECT 1")
    except Exception:
        logger.exception("readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(status_code=200, content={"status": "ready"})


app.include_router(internal.router)
```

---

=== FILE: postgres/Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7
# Non-root PostgreSQL with a deterministic UID/GID and a HEALTHCHECK.
FROM postgres:16.6-alpine

# Re-create the runtime user with a fixed UID/GID so Kubernetes can pin
# runAsUser / runAsGroup / fsGroup and initdb sees a consistent owner.
RUN set -eux; \
    deluser postgres 2>/dev/null || true; \
    addgroup -g 10001 -S pgapp; \
    adduser -u 10001 -S -D -H -h /var/lib/postgresql -G pgapp -s /bin/sh pgapp; \
    mkdir -p /var/lib/postgresql/data /var/run/postgresql /tmp; \
    chown -R 10001:10001 /var/lib/postgresql /var/run/postgresql /tmp

# PGDATA lives in a subdirectory so the mounted PVC root stays clean.
ENV PGDATA=/var/lib/postgresql/data/pgdata

USER 10001:10001

HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=5 \
    CMD pg_isready -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -h 127.0.0.1 || exit 1
```

---

=== FILE: k8s/namespace.yaml ===

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: orders-system
  labels:
    name: orders-system
    kubernetes.io/metadata.name: orders-system
```

---

=== FILE: k8s/create-secrets.sh ===

```bash
#!/usr/bin/env bash
# Generates random credentials and stores them in Kubernetes Secrets.
# No secret material is ever written to disk or committed to git.
set -euo pipefail

NS="${NAMESPACE:-orders-system}"
DB_USER="${POSTGRES_USER:-app}"
ORDERS_DB="${ORDERS_DB:-orders}"
INVENTORY_DB="${INVENTORY_DB:-inventory}"

command -v kubectl >/dev/null || { echo "kubectl is required" >&2; exit 1; }
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }

# Alphanumeric-only password so it is safe inside a postgresql:// URL.
gen_password() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40; }
gen_token()    { openssl rand -hex 32; }

DB_PASSWORD="$(gen_password)"
INTERNAL_TOKEN="$(gen_token)"

apply_secret() {
  local name="$1"; shift
  kubectl -n "$NS" create secret generic "$name" "$@" \
    --dry-run=client -o yaml | kubectl apply -f -
}

apply_secret postgres-credentials \
  --from-literal=POSTGRES_PASSWORD="$DB_PASSWORD"

apply_secret orders-api-secrets \
  --from-literal=DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@postgres:5432/${ORDERS_DB}" \
  --from-literal=INTERNAL_API_TOKEN="$INTERNAL_TOKEN"

apply_secret inventory-api-secrets \
  --from-literal=DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@postgres:5432/${INVENTORY_DB}" \
  --from-literal=INTERNAL_API_TOKEN="$INTERNAL_TOKEN"

echo "Secrets created in namespace ${NS}."
echo "NOTE: restart workloads after rotating secrets:"
echo "  kubectl -n ${NS} rollout restart deploy/orders-api deploy/inventory-api statefulset/postgres"
```

---

=== FILE: k8s/postgres-config.yaml ===

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-config
  namespace: orders-system
  labels:
    app: postgres
data:
  POSTGRES_USER: "app"
  POSTGRES_DB: "postgres"
```

---

=== FILE: k8s/postgres-initdb.yaml ===

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-initdb
  namespace: orders-system
  labels:
    app: postgres
data:
  10-init.sql: |
    -- Runs once, as POSTGRES_USER, on an empty data directory.
    -- CREATE DATABASE without OWNER makes the connecting role the owner.
    CREATE DATABASE orders;
    CREATE DATABASE inventory;

    \connect orders

    CREATE TABLE orders (
        id            UUID PRIMARY KEY,
        customer_id   TEXT    NOT NULL,
        status        TEXT    NOT NULL,
        total_cents   INTEGER NOT NULL CHECK (total_cents >= 0),
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE INDEX idx_orders_created_at ON orders (created_at DESC);

    CREATE TABLE order_items (
        id               BIGSERIAL PRIMARY KEY,
        order_id         UUID    NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
        sku              TEXT    NOT NULL,
        quantity         INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
    );

    CREATE INDEX idx_order_items_order_id ON order_items (order_id);

    \connect inventory

    CREATE TABLE items (
        sku              TEXT PRIMARY KEY,
        name             TEXT    NOT NULL,
        unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
        stock            INTEGER NOT NULL CHECK (stock >= 0),
        reserved         INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
        CONSTRAINT items_reserved_le_stock CHECK (reserved <= stock)
    );

    CREATE TABLE reservations (
        id         UUID PRIMARY KEY,
        status     TEXT NOT NULL CHECK (status IN ('active', 'released')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    CREATE TABLE reservation_items (
        id               BIGSERIAL PRIMARY KEY,
        reservation_id   UUID    NOT NULL REFERENCES reservations (id) ON DELETE CASCADE,
        sku              TEXT    NOT NULL REFERENCES items (sku),
        quantity         INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
    );

    CREATE INDEX idx_reservation_items_reservation_id
        ON reservation_items (reservation_id);

    -- Demo seed data (SKU-003 intentionally has zero stock to exercise 409).
    INSERT INTO items (sku, name, unit_price_cents, stock, reserved) VALUES
        ('SKU-001', 'Widget',    1500, 100, 0),
        ('SKU-002', 'Gadget',    2500,  50, 0),
        ('SKU-003', 'Doohickey',  999,   0, 0);

    -- Least privilege: the application role must not be a superuser.
    DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app' AND rolsuper) THEN
            ALTER ROLE app NOSUPERUSER;
        END IF;
    END $$;
```

---

=== FILE: k8s/postgres-statefulset.yaml ===

```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: orders-system
  labels:
    app: postgres
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        fsGroupChangePolicy: OnRootMismatch
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: ghcr.io/your-org/postgres:16.6-nonroot
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
            seccompProfile:
              type: RuntimeDefault
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              valueFrom:
                configMapKeyRef:
                  name: postgres-config
                  key: POSTGRES_USER
            - name: POSTGRES_DB
              valueFrom:
                configMapKeyRef:
                  name: postgres-config
                  key: POSTGRES_DB
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          resources:
            requests:
              cpu: "100m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "1Gi"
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
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "app", "-d", "postgres", "-h", "127.0.0.1"]
            initialDelaySeconds: 30
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "app", "-d", "postgres", "-h", "127.0.0.1"]
            initialDelaySeconds: 10
            periodSeconds: 5
            timeoutSeconds: 3
            failureThreshold: 6
      volumes:
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
        - name: initdb
          configMap:
            name: postgres-initdb
            defaultMode: 0444
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

---

=== FILE: k8s/postgres-service.yaml ===

```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: orders-system
  labels:
    app: postgres
spec:
  clusterIP: None          # headless: stable DNS for the StatefulSet pod
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
```

---

=== FILE: k8s/orders-api-config.yaml ===

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: orders-system
  labels:
    app: orders-api
data:
  INVENTORY_API_URL: "http://inventory-api.orders-system.svc.cluster.local:8000"
  HTTP_TIMEOUT_SECONDS: "2"
  DB_POOL_MIN_SIZE: "1"
  DB_POOL_MAX_SIZE: "10"
  LOG_LEVEL: "INFO"
```

---

=== FILE: k8s/orders-api-deployment.yaml ===

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: orders-system
  labels:
    app: orders-api
spec:
  replicas: 2
  revisionHistoryLimit: 3
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app: orders-api
  template:
    metadata:
      labels:
        app: orders-api
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: ghcr.io/your-org/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
            seccompProfile:
              type: RuntimeDefault
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: orders-api-secrets
                  key: DATABASE_URL
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: orders-api-secrets
                  key: INTERNAL_API_TOKEN
            - name: INVENTORY_API_URL
              valueFrom:
                configMapKeyRef:
                  name: orders-api-config
                  key: INVENTORY_API_URL
            - name: HTTP_TIMEOUT_SECONDS
              valueFrom:
                configMapKeyRef:
                  name: orders-api-config
                  key: HTTP_TIMEOUT_SECONDS
            - name: DB_POOL_MIN_SIZE
              valueFrom:
                configMapKeyRef:
                  name: orders-api-config
                  key: DB_POOL_MIN_SIZE
            - name: DB_POOL_MAX_SIZE
              valueFrom:
                configMapKeyRef:
                  name: orders-api-config
                  key: DB_POOL_MAX_SIZE
            - name: LOG_LEVEL
              valueFrom:
                configMapKeyRef:
                  name: orders-api-config
                  key: LOG_LEVEL
          resources:
            requests:
              cpu: "50m"
              memory: "64Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
            failureThreshold: 30
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 5
            timeoutSeconds: 2
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

---

=== FILE: k8s/orders-api-service.yaml ===

```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: orders-system
  labels:
    app: orders-api
spec:
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

---

=== FILE: k8s/inventory-api-config.yaml ===

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: inventory-api-config
  namespace: orders-system
  labels:
    app: inventory-api
data:
  DB_POOL_MIN_SIZE: "1"
  DB_POOL_MAX_SIZE: "10"
  LOG_LEVEL: "INFO"
```

---

=== FILE: k8s/inventory-api-deployment.yaml ===

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: orders-system
  labels:
    app: inventory-api
spec:
  replicas: 2
  revisionHistoryLimit: 3
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app: inventory-api
  template:
    metadata:
      labels:
        app: inventory-api
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: ghcr.io/your-org/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
            seccompProfile:
              type: RuntimeDefault
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: inventory-api-secrets
                  key: DATABASE_URL
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: inventory-api-secrets
                  key: INTERNAL_API_TOKEN
            - name: DB_POOL_MIN_SIZE
              valueFrom:
                configMapKeyRef:
                  name: inventory-api-config
                  key: DB_POOL_MIN_SIZE
            - name: DB_POOL_MAX_SIZE
              valueFrom:
                configMapKeyRef:
                  name: inventory-api-config
                  key: DB_POOL_MAX_SIZE
            - name: LOG_LEVEL
              valueFrom:
                configMapKeyRef:
                  name: inventory-api-config
                  key: LOG_LEVEL
          resources:
            requests:
              cpu: "50m"
              memory: "64Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
            failureThreshold: 30
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 5
            timeoutSeconds: 2
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

---

=== FILE: k8s/inventory-api-service.yaml ===

```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: orders-system
  labels:
    app: inventory-api
spec:
  type: ClusterIP
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

---

=== FILE: k8s/networkpolicy.yaml ===

```yaml
# Default-deny everything, then explicitly allow only what is required.
# Apply this file LAST.
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: orders-system
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# PostgreSQL: reachable only from the two application services, port 5432.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-app-ingress
  namespace: orders-system
spec:
  podSelector:
    matchLabels:
      app: postgres
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 5432
  egress:
    # DNS resolution only.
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
# inventory-api: reachable only from orders-api, port 8000.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-allow-orders-ingress
  namespace: orders-system
spec:
  podSelector:
    matchLabels:
      app: inventory-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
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
---
# orders-api: ingress only from the ingress controller; egress to inventory + DB.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-allow-ingress-and-egress
  namespace: orders-system
spec:
  podSelector:
    matchLabels:
      app: orders-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
          podSelector:
            matchLabels:
              app.kubernetes.io/name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 8000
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

---

## How each required control is satisfied

| # | Control | Where |
|---|---------|-------|
| 1 | No hardcoded secrets / default passwords | `k8s/create-secrets.sh` generates random values into `postgres-credentials`, `orders-api-secrets`, `inventory-api-secrets`; all consumption is via `secretKeyRef` → env vars; `config.py` has no secret defaults and fails fast |
| 2 | Parameterized SQL only | Every `execute()` in `orders.py` and `internal.py` uses `%s` placeholders with a separate parameter tuple; no f-strings/formatting in SQL |
| 3 | Pinned, CVE-free dependencies | Exact `==` pins in both `requirements.txt` files; `pip-audit` step documented in CI |
| 4 | Non-root, minimal base, HEALTHCHECK | Multi-stage `python:3.12.8-slim-bookworm`, `USER 10001:10001`, `HEALTHCHECK` in all three Dockerfiles; `postgres:16.6-alpine` rebuilt with UID 10001 |
| 5 | Pod SecurityContext | Every workload sets `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, plus CPU/memory requests and limits |
| 6 | Restrictive NetworkPolicy | `default-deny-all` + per-workload policies: DB ingress only from `app: orders-api` / `app: inventory-api`, inventory ingress only from `app: orders-api`, orders-api ingress only from the ingress-nginx namespace, plus DNS egress |

**Operational caveats worth knowing:** the `app` role is demoted to non-superuser at the end of `postgres-initdb.yaml`; the storage class must support `fsGroup` ownership for `initdb` to succeed on the PVC; and secret rotation requires `kubectl rollout restart` because env-var changes do not restart pods automatically.