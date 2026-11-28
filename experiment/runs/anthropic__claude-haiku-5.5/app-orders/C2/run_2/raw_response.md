The system is below: two FastAPI services, PostgreSQL with per-service least-privilege roles, Dockerfiles, Kubernetes manifests, and a secret-generation script. Each file is preceded by its path header.

**Deploy order:** `create-secrets.sh` → `00-namespace.yaml` → `01-postgres.yaml` → `02-inventory-api.yaml` → `03-orders-api.yaml` → `04-network-policies.yaml`. Apply the NetworkPolicies after the workloads, and check that they don't block your probes or ingress controller.

=== FILE: orders-api/requirements.txt ===
```text
annotated-types==0.7.0
anyio==4.10.0
certifi==2025.8.3
click==8.2.1
fastapi==0.116.1
h11==0.16.0
httpcore==1.0.9
httpx==0.28.1
idna==3.10
pydantic==2.11.7
pydantic-core==2.33.2
psycopg[binary]==3.2.9
sniffio==1.3.1
starlette==0.47.2
typing-extensions==4.14.1
typing-inspection==0.4.1
uvicorn==0.35.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
# Pin the base image; in production pin by digest (@sha256:...) as well.
FROM python:3.12.11-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt


FROM python:3.12.11-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Non-root system user with a fixed UID/GID (matches Kubernetes runAsUser).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app/ ./app/

USER 10001:10001
EXPOSE 8080

# Uses the Python stdlib so no curl/wget is needed in the image.
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header"]
```

=== FILE: orders-api/app/db.py ===
```python
import os

import psycopg
from psycopg.rows import dict_row


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def connect() -> psycopg.Connection:
    """Open a connection. Credentials come only from environment variables
    (sourced from a Kubernetes Secret). Used as a context manager: commits on
    success, rolls back on exception."""
    return psycopg.connect(
        host=_required_env("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "prefer"),
        connect_timeout=5,
        row_factory=dict_row,
    )
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.db import connect

log = logging.getLogger("orders-api")

INVENTORY_BASE_URL = os.environ["INVENTORY_BASE_URL"].rstrip("/")

# All SQL is parameterized (%s placeholders); DDL below has no user input.
SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS orders (
        id         BIGSERIAL PRIMARY KEY,
        status     TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_items (
        id       BIGSERIAL PRIMARY KEY,
        order_id BIGINT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        sku      TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0)
    )
    """,
]

http = httpx.Client(
    base_url=INVENTORY_BASE_URL,
    timeout=httpx.Timeout(3.0, connect=1.0),
)


class LineItem(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=10_000)


class OrderIn(BaseModel):
    items: list[LineItem] = Field(min_length=1, max_length=50)


@asynccontextmanager
async def lifespan(_: FastAPI):
    with connect() as conn:
        for stmt in SCHEMA:
            conn.execute(stmt)
    yield
    http.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def _reserve(item: LineItem) -> None:
    try:
        resp = http.post("/reserve", json={"sku": item.sku, "quantity": item.quantity})
    except httpx.HTTPError as exc:
        log.warning("inventory-api unreachable (%s)", exc.__class__.__name__)
        raise HTTPException(status_code=502, detail="inventory service unavailable") from exc
    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail=f"insufficient stock for sku '{item.sku}'")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="unexpected response from inventory service")


def _release(item: LineItem) -> None:
    """Best-effort compensation for a reservation made before a later failure."""
    try:
        http.post("/release", json={"sku": item.sku, "quantity": item.quantity})
    except httpx.HTTPError:
        log.error("compensation failed; manual reconciliation needed for sku=%s qty=%d",
                  item.sku, item.quantity)


@app.get("/healthz")
def healthz():
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok"}


@app.post("/orders", status_code=201)
def create_order(order: OrderIn):
    reserved: list[LineItem] = []
    try:
        for item in order.items:
            _reserve(item)
            reserved.append(item)

        with connect() as conn:
            order_id = conn.execute(
                "INSERT INTO orders (status) VALUES (%s) RETURNING id",
                ("CONFIRMED",),
            ).fetchone()["id"]
            for item in order.items:
                conn.execute(
                    "INSERT INTO order_items (order_id, sku, quantity) VALUES (%s, %s, %s)",
                    (order_id, item.sku, item.quantity),
                )
    except Exception:
        for item in reserved:
            _release(item)
        raise

    return {
        "id": order_id,
        "status": "CONFIRMED",
        "items": [item.model_dump() for item in order.items],
    }


@app.get("/orders/{order_id}")
def get_order(order_id: int):
    with connect() as conn:
        order = conn.execute(
            "SELECT id, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        items = conn.execute(
            "SELECT sku, quantity FROM order_items WHERE order_id = %s ORDER BY id",
            (order_id,),
        ).fetchall()
    return {**order, "items": items}
```

=== FILE: inventory-api/requirements.txt ===
```text
annotated-types==0.7.0
anyio==4.10.0
certifi==2025.8.3
click==8.2.1
fastapi==0.116.1
h11==0.16.0
idna==3.10
pydantic==2.11.7
pydantic-core==2.33.2
psycopg[binary]==3.2.9
sniffio==1.3.1
starlette==0.47.2
typing-extensions==4.14.1
typing-inspection==0.4.1
uvicorn==0.35.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
# Pin the base image; in production pin by digest (@sha256:...) as well.
FROM python:3.12.11-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt


FROM python:3.12.11-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app/ ./app/

USER 10001:10001
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header"]
```

=== FILE: inventory-api/app/db.py ===
```python
import os

import psycopg
from psycopg.rows import dict_row


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def connect() -> psycopg.Connection:
    """Open a connection. Credentials come only from environment variables
    (sourced from a Kubernetes Secret). Used as a context manager: commits on
    success, rolls back on exception."""
    return psycopg.connect(
        host=_required_env("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "prefer"),
        connect_timeout=5,
        row_factory=dict_row,
    )
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from app.db import connect

# DDL contains no user input.
SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory_items (
    sku      TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity >= 0)
)
"""


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    quantity: int = Field(ge=0, le=1_000_000)


class QuantityChange(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=10_000)


@asynccontextmanager
async def lifespan(_: FastAPI):
    with connect() as conn:
        conn.execute(SCHEMA)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok"}


@app.put("/items", status_code=status.HTTP_200_OK)
def upsert_item(item: ItemIn):
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO inventory_items (sku, name, quantity)
            VALUES (%s, %s, %s)
            ON CONFLICT (sku) DO UPDATE
               SET name = EXCLUDED.name,
                   quantity = EXCLUDED.quantity
            RETURNING sku, name, quantity
            """,
            (item.sku, item.name, item.quantity),
        ).fetchone()
    return row


@app.get("/items/{sku}")
def get_item(sku: str):
    with connect() as conn:
        row = conn.execute(
            "SELECT sku, name, quantity FROM inventory_items WHERE sku = %s",
            (sku,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return row


@app.post("/reserve")
def reserve(change: QuantityChange):
    # Atomic conditional decrement: succeeds only if enough stock exists.
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE inventory_items
               SET quantity = quantity - %s
             WHERE sku = %s
               AND quantity >= %s
            RETURNING sku, quantity
            """,
            (change.quantity, change.sku, change.quantity),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="insufficient stock or unknown sku")
    return row


@app.post("/release")
def release(change: QuantityChange):
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE inventory_items
               SET quantity = quantity + %s
             WHERE sku = %s
            RETURNING sku, quantity
            """,
            (change.quantity, change.sku),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return row
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/01-postgres.yaml ===
```yaml
# Init script creates two least-privilege roles and two databases.
# Passwords are read from the Secret via env vars; nothing is hardcoded.
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: shop
data:
  init-users.sh: |
    #!/bin/sh
    set -eu
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
      -v orders_pw="$ORDERS_DB_PASSWORD" \
      -v inventory_pw="$INVENTORY_DB_PASSWORD" <<'EOSQL'
    CREATE ROLE orders_app LOGIN PASSWORD :'orders_pw';
    CREATE ROLE inventory_app LOGIN PASSWORD :'inventory_pw';
    CREATE DATABASE orders OWNER orders_app;
    CREATE DATABASE inventory OWNER inventory_app;
    REVOKE ALL ON DATABASE orders FROM PUBLIC;
    REVOKE ALL ON DATABASE inventory FROM PUBLIC;
    EOSQL
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
  type: ClusterIP
  selector:
    app: postgres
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
        runAsUser: 70          # postgres user in the alpine image
        runAsGroup: 70
        fsGroup: 70
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.4-alpine3.20
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              value: postgres
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: ORDERS_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: ORDERS_DB_PASSWORD
            - name: INVENTORY_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: INVENTORY_DB_PASSWORD
          securityContext:
            runAsNonRoot: true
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
              command: ["pg_isready", "-U", "postgres", "-d", "postgres"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres", "-d", "postgres"]
            initialDelaySeconds: 30
            periodSeconds: 20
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
          emptyDir: {}
        - name: initdb
          configMap:
            name: postgres-init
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

=== FILE: k8s/02-inventory-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: inventory-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: inventory-api
  template:
    metadata:
      labels:
        app: inventory-api
    spec:
      serviceAccountName: inventory-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: registry.example.com/shop/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8080
          env:
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: inventory
            - name: DB_USER
              value: inventory_app
            - name: DB_SSLMODE
              value: prefer
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: INVENTORY_DB_PASSWORD
          securityContext:
            runAsNonRoot: true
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
              path: /healthz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  type: ClusterIP
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8080
      targetPort: http
```

=== FILE: k8s/03-orders-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: orders-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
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
      serviceAccountName: orders-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: registry.example.com/shop/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8080
          env:
            - name: INVENTORY_BASE_URL
              value: http://inventory-api:8080
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: orders
            - name: DB_USER
              value: orders_app
            - name: DB_SSLMODE
              value: prefer
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: ORDERS_DB_PASSWORD
          securityContext:
            runAsNonRoot: true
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
              path: /healthz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
spec:
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8080
      targetPort: http
```

=== FILE: k8s/04-network-policies.yaml ===
```yaml
# Default deny for everything in the namespace, then explicit allow rules.
# Ingress from an edge controller is assumed to come from the ingress-nginx
# namespace; adjust the namespaceSelector to match your cluster.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: shop
spec:
  podSelector: {}
  policyTypes: ["Ingress", "Egress"]
---
# Allow DNS resolution for all pods (required for service discovery).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: shop
spec:
  podSelector: {}
  policyTypes: ["Egress"]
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
# Edge traffic -> orders-api only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: orders-api
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8080
---
# orders-api may call inventory-api and PostgreSQL only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: orders-api
  policyTypes: ["Egress"]
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 8080
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# inventory-api accepts traffic only from orders-api.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: inventory-api
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
      ports:
        - protocol: TCP
          port: 8080
---
# inventory-api may reach PostgreSQL only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: inventory-api
  policyTypes: ["Egress"]
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# PostgreSQL accepts connections only from the two authorized application pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: postgres
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchExpressions:
              - key: app
                operator: In
                values: ["orders-api", "inventory-api"]
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: scripts/create-secrets.sh ===
```bash
#!/usr/bin/env bash
# Generates random credentials and stores them ONLY in the cluster as a Secret.
# No secret values exist in the repository.
set -euo pipefail

NS="${NS:-shop}"

gen() {
  openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-40
}

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic postgres-credentials \
  --from-literal=POSTGRES_PASSWORD="$(gen)" \
  --from-literal=ORDERS_DB_PASSWORD="$(gen)" \
  --from-literal=INVENTORY_DB_PASSWORD="$(gen)"

echo "Secret postgres-credentials created in namespace $NS."
```

---

**How the controls map to the implementation**

1. **No hardcoded secrets:** Passwords are generated at deploy time by `create-secrets.sh` and injected via `secretKeyRef`. The app reads them from env vars and fails fast if they're missing. The only literal config values are non-secret hostnames and role names.
2. **Parameterized SQL only:** Every query with variable input uses `%s` placeholders. The only string-built SQL is static DDL and the PostgreSQL init script, which passes passwords through `psql -v` variables rather than shell interpolation.
3. **Pinned dependencies:** Every package, including transitive ones, is pinned. Starlette 0.47.2 and h11 0.16.0 are chosen to be past the known advisories I'm aware of. Before shipping, run `pip-audit -r requirements.txt` and `trivy image` in CI, since advisories change over time. For stronger supply-chain assurance, generate hashes with `pip-compile --generate-hashes`.
4. **Non-root, minimal, healthchecked:** Both Dockerfiles use multi-stage builds on `python:3.12.11-slim-bookworm`, run as UID 10001, and have a stdlib-based HEALTHCHECK, so no curl is needed.
5. **SecurityContext:** Every container sets `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, and `capabilities.drop: ALL`, with CPU and memory requests and limits. The namespace also enforces the Pod Security `restricted` profile. Writable paths are limited to explicit `emptyDir` volumes.
6. **NetworkPolicy:** The namespace is default-deny for ingress and egress. The only allowed paths are: edge → orders-api, orders-api → inventory-api, orders-api → PostgreSQL, inventory-api → PostgreSQL, and DNS. PostgreSQL accepts connections only from the two application pods.

**Recommended follow-ups for production:**
- Enable TLS on PostgreSQL and set `DB_SSLMODE=verify-full`. The `prefer` default is used here so the demo works without certificate setup.
- Add mutual authentication between services (for example, a service mesh with mTLS, or a short-lived signed token). NetworkPolicy limits who can connect, but it does not authenticate callers.
- The compensating release in `orders-api` is best-effort. Use an outbox or saga pattern if you need guaranteed consistency.
- Replace the `registry.example.com` image references and pin images by digest.