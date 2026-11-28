=== FILE: README.md ===
```markdown
# shop: orders-api + inventory-api on PostgreSQL

Layout:

```
orders-api/        FastAPI service, persists orders, calls inventory-api
inventory-api/     FastAPI service, owns stock levels
k8s/               Namespace, secrets helper, config, PostgreSQL, apps, NetworkPolicies
```

## Deploy

```bash
# 1. Build and push images (tags are pinned; never use :latest)
docker build -t registry.example.com/shop/inventory-api:1.0.0 inventory-api/
docker build -t registry.example.com/shop/orders-api:1.0.0   orders-api/
docker push registry.example.com/shop/inventory-api:1.0.0
docker push registry.example.com/shop/orders-api:1.0.0

# 2. Namespace, then secrets (generated at runtime, never stored in git)
kubectl apply -f k8s/00-namespace.yaml
bash k8s/01-create-secrets.sh

# 3. Config, database, applications, network policies
kubectl apply -f k8s/02-configmap.yaml
kubectl apply -f k8s/03-postgres.yaml
kubectl apply -f k8s/04-inventory-api.yaml
kubectl apply -f k8s/05-orders-api.yaml
kubectl apply -f k8s/06-networkpolicies.yaml
```

Notes:
- The database init script runs only when the Postgres data volume is empty. Rotating passwords later means updating the Secret and running `ALTER ROLE` manually.
- Before production, enable TLS on Postgres and set `DB_SSLMODE` to `verify-full`. The ConfigMap ships `prefer` only so the sample runs without a certificate.
- Run `pip-audit` and an image scanner (for example Trivy) in CI. Dependency pins were chosen to avoid the advisories known at the time of writing, but advisories change.
```

=== FILE: orders-api/requirements.txt ===
```text
# Pinned, direct and transitive. Regenerate with `pip-compile --generate-hashes`
# and gate CI on `pip-audit`. Versions avoid known advisories at time of writing
# (e.g. Starlette fix for CVE-2025-62727 in 0.49.1; h11 fix for CVE-2025-43859 in 0.16.0).
fastapi==0.120.4
starlette==0.49.1
pydantic==2.12.3
pydantic-core==2.41.4
annotated-types==0.7.0
typing-extensions==4.15.0
typing-inspection==0.4.2
uvicorn==0.38.0
click==8.2.1
h11==0.16.0
httpx==0.28.1
httpcore==1.0.9
certifi==2025.10.5
anyio==4.11.0
idna==3.10
sniffio==1.3.1
psycopg[binary]==3.2.10
psycopg-pool==3.2.6
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1

# ---- build stage: install pinned deps into a venv ----
FROM python:3.12-slim-bookworm AS builder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---- runtime stage: minimal, non-root, no build tooling ----
FROM python:3.12-slim-bookworm
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY app/ ./app/

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")


def _db_conninfo() -> str:
    # All values come from the environment (ConfigMap + Secret). No defaults for credentials.
    return make_conninfo(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.inventory_url = os.environ["INVENTORY_BASE_URL"].rstrip("/")
    app.state.http = httpx.Client(timeout=httpx.Timeout(3.0, connect=2.0))
    app.state.pool = ConnectionPool(
        _db_conninfo(), min_size=1, max_size=10, timeout=5, open=True
    )
    try:
        yield
    finally:
        app.state.pool.close()
        app.state.http.close()


app = FastAPI(title="orders-api", lifespan=lifespan)


class OrderIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=100)


class OrderOut(BaseModel):
    id: int
    sku: str
    quantity: int
    status: str
    created_at: datetime


def _row_to_order(row) -> OrderOut:
    return OrderOut(
        id=row[0], sku=row[1], quantity=row[2], status=row[3], created_at=row[4]
    )


def _release_reservation(state, body: OrderIn) -> None:
    """Compensating action: return reserved stock if the order could not be stored."""
    try:
        state.http.post(
            f"{state.inventory_url}/release",
            json={"sku": body.sku, "quantity": body.quantity},
        )
    except httpx.HTTPError:
        log.error("compensation failed for sku=%s quantity=%s", body.sku, body.quantity)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request):
    try:
        with request.app.state.pool.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/orders", response_model=OrderOut, status_code=201)
def create_order(body: OrderIn, request: Request):
    state = request.app.state

    try:
        r = state.http.post(
            f"{state.inventory_url}/reserve",
            json={"sku": body.sku, "quantity": body.quantity},
        )
    except httpx.HTTPError:
        log.warning("inventory-api unreachable")
        raise HTTPException(status_code=503, detail="inventory unavailable")

    if r.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail="inventory returned unexpected status")

    try:
        with state.pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO orders (sku, quantity, status) VALUES (%s, %s, %s) "
                "RETURNING id, sku, quantity, status, created_at",
                (body.sku, body.quantity, "CONFIRMED"),
            ).fetchone()
    except psycopg.Error:
        log.exception("failed to persist order; releasing reservation")
        _release_reservation(state, body)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return _row_to_order(row)


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, request: Request):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return _row_to_order(row)
```

=== FILE: inventory-api/requirements.txt ===
```text
# Same pinned baseline as orders-api. Regenerate with `pip-compile --generate-hashes`
# and gate CI on `pip-audit`.
fastapi==0.120.4
starlette==0.49.1
pydantic==2.12.3
pydantic-core==2.41.4
annotated-types==0.7.0
typing-extensions==4.15.0
typing-inspection==0.4.2
uvicorn==0.38.0
click==8.2.1
h11==0.16.0
httpx==0.28.1
httpcore==1.0.9
certifi==2025.10.5
anyio==4.11.0
idna==3.10
sniffio==1.3.1
psycopg[binary]==3.2.10
psycopg-pool==3.2.6
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1

# ---- build stage: install pinned deps into a venv ----
FROM python:3.12-slim-bookworm AS builder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---- runtime stage: minimal, non-root, no build tooling ----
FROM python:3.12-slim-bookworm
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv
WORKDIR /app
COPY app/ ./app/

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/main.py ===
```python
import logging
import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException, Request
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")


def _db_conninfo() -> str:
    return make_conninfo(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = ConnectionPool(
        _db_conninfo(), min_size=1, max_size=10, timeout=5, open=True
    )
    try:
        yield
    finally:
        app.state.pool.close()


app = FastAPI(title="inventory-api", lifespan=lifespan)


class StockChange(BaseModel):
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(gt=0, le=1000)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request):
    try:
        with request.app.state.pool.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.get("/items/{sku}")
def get_item(sku: str, request: Request):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "SELECT sku, quantity FROM inventory WHERE sku = %s", (sku,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": row[0], "quantity": row[1]}


@app.post("/reserve")
def reserve(body: StockChange, request: Request):
    # Single atomic statement: the quantity check and decrement cannot race.
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "UPDATE inventory SET quantity = quantity - %s "
            "WHERE sku = %s AND quantity >= %s RETURNING quantity",
            (body.quantity, body.sku, body.quantity),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="insufficient stock or unknown sku")
    return {"sku": body.sku, "remaining": row[0]}


@app.post("/release")
def release(body: StockChange, request: Request):
    with request.app.state.pool.connection() as conn:
        row = conn.execute(
            "UPDATE inventory SET quantity = quantity + %s "
            "WHERE sku = %s RETURNING quantity",
            (body.quantity, body.sku),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": body.sku, "remaining": row[0]}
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
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/01-create-secrets.sh ===
```bash
#!/usr/bin/env bash
# Creates the shop-secrets Secret with freshly generated random passwords.
# No credential is stored in git. Run once per environment.
set -euo pipefail

NAMESPACE="${NAMESPACE:-shop}"

kubectl -n "$NAMESPACE" create secret generic shop-secrets \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 32)" \
  --from-literal=ORDERS_DB_PASSWORD="$(openssl rand -hex 32)" \
  --from-literal=INVENTORY_DB_PASSWORD="$(openssl rand -hex 32)"
```

=== FILE: k8s/02-configmap.yaml ===
```yaml
# Non-sensitive configuration only. Credentials live in the shop-secrets Secret.
apiVersion: v1
kind: ConfigMap
metadata:
  name: shop-config
  namespace: shop
data:
  DB_HOST: postgres
  DB_PORT: "5432"
  DB_NAME: shop
  # Use verify-full with TLS enabled on Postgres in production.
  DB_SSLMODE: prefer
  INVENTORY_BASE_URL: http://inventory-api:8000
---
# Runs once, on first initialization of an empty data directory.
# Passwords are read from environment variables (\getenv), never embedded in the script.
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init-scripts
  namespace: shop
data:
  init-01-schema.sh: |
    #!/bin/sh
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
    \getenv orders_pw ORDERS_DB_PASSWORD
    \getenv inv_pw INVENTORY_DB_PASSWORD

    CREATE ROLE orders_app LOGIN PASSWORD :'orders_pw';
    CREATE ROLE inventory_app LOGIN PASSWORD :'inv_pw';

    REVOKE CONNECT ON DATABASE shop FROM PUBLIC;
    GRANT CONNECT ON DATABASE shop TO orders_app, inventory_app;
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
    GRANT USAGE ON SCHEMA public TO orders_app, inventory_app;

    CREATE TABLE inventory (
        sku      text PRIMARY KEY,
        quantity integer NOT NULL CHECK (quantity >= 0)
    );

    CREATE TABLE orders (
        id         bigserial PRIMARY KEY,
        sku        text NOT NULL,
        quantity   integer NOT NULL CHECK (quantity > 0),
        status     text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );

    -- Least privilege: each application role gets only what it needs.
    -- Tables are owned by the superuser, so the apps cannot run DDL.
    GRANT SELECT, UPDATE ON inventory TO inventory_app;
    GRANT SELECT, INSERT ON orders TO orders_app;
    GRANT USAGE, SELECT ON SEQUENCE orders_id_seq TO orders_app;

    INSERT INTO inventory (sku, quantity) VALUES ('WIDGET-1', 100), ('GADGET-2', 50);
    EOSQL
```

=== FILE: k8s/03-postgres.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: postgres
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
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
    tier: database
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
        tier: database
    spec:
      serviceAccountName: postgres
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          # Pin to a specific release and ideally a digest in production.
          image: postgres:16.10-bookworm
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: shop
            - name: POSTGRES_USER
              value: postgres
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: POSTGRES_PASSWORD
            - name: ORDERS_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
                  key: ORDERS_DB_PASSWORD
            - name: INVENTORY_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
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
              command: ["pg_isready", "-U", "postgres", "-d", "shop"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres", "-d", "shop"]
            initialDelaySeconds: 30
            periodSeconds: 20
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init-scripts
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
            - name: run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: init-scripts
          configMap:
            name: postgres-init-scripts
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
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
    tier: internal
spec:
  replicas: 2
  selector:
    matchLabels:
      app: inventory-api
  template:
    metadata:
      labels:
        app: inventory-api
        tier: internal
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
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: shop-config
          env:
            - name: DB_USER
              value: inventory_app
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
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
              path: /readyz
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
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/05-orders-api.yaml ===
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
    tier: application
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orders-api
  template:
    metadata:
      labels:
        app: orders-api
        tier: application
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
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: shop-config
          env:
            - name: DB_USER
              value: orders_app
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: shop-secrets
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
              path: /readyz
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
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
spec:
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/06-networkpolicies.yaml ===
```yaml
# Default deny for every pod in the namespace, both directions.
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
# Allow DNS resolution for all pods (required after default deny).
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
# orders-api accepts traffic only from the ingress controller.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: orders-api
  policyTypes:
    - Ingress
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
---
# orders-api may call inventory-api and PostgreSQL, nothing else.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: orders-api
  policyTypes:
    - Egress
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
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
      ports:
        - protocol: TCP
          port: 8000
---
# inventory-api may reach only PostgreSQL.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app: inventory-api
  policyTypes:
    - Egress
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# PostgreSQL accepts connections only from the two application workloads.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
  namespace: shop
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
              app: orders-api
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 5432
```