=== FILE: app/__init__.py ===

```python
```

=== FILE: app/main.py ===

```python
"""
Products microservice: FastAPI + PostgreSQL.

Security properties:
- No secrets or default credentials in code. All DB settings come from environment
  variables; DB_PASSWORD and DB_USER are injected from a Kubernetes Secret.
- Parameterized SQL only (psycopg placeholders %s). No string formatting of SQL.
- Connection string is assembled with psycopg's make_conninfo, which escapes values.
- Input validated by Pydantic (extra fields rejected, length/range bounds).
- Error responses do not leak database internals.
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("products-api")

# Static DDL: contains no user input.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id           BIGSERIAL PRIMARY KEY,
    name         VARCHAR(200) NOT NULL,
    description  VARCHAR(2000),
    price_cents  INTEGER NOT NULL CHECK (price_cents >= 0),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        # Fail fast; never fall back to a default credential.
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_conninfo() -> str:
    return make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout="5",
    )


class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=2_147_483_647)


class ProductOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price_cents: int


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = ConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=10,
        timeout=5.0,
        open=False,
        kwargs={"row_factory": dict_row},
    )
    pool.open(wait=True, timeout=30.0)
    try:
        with pool.connection() as conn:
            conn.execute(SCHEMA_SQL)
        app.state.pool = pool
        logger.info("Database pool ready")
        yield
    finally:
        pool.close()


app = FastAPI(
    title="products-api",
    version="1.0.0",
    lifespan=lifespan,
)


def get_pool(request: Request) -> ConnectionPool:
    return request.app.state.pool


@app.get("/livez", include_in_schema=False)
def livez() -> dict:
    """Liveness: process is up. Does not touch the database."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz(pool: ConnectionPool = Depends(get_pool)) -> dict:
    """Readiness: database is reachable."""
    try:
        with pool.connection(timeout=2.0) as conn:
            conn.execute("SELECT 1")
    except Exception:
        logger.exception("Readiness check failed")
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut)
def get_product(
    product_id: int = Path(..., ge=1),
    pool: ConnectionPool = Depends(get_pool),
) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT id, name, description, price_cents FROM products WHERE id = %s",
            (product_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="product not found")
    return row


@app.post("/products", response_model=ProductOut, status_code=201)
def create_product(
    payload: ProductIn,
    pool: ConnectionPool = Depends(get_pool),
) -> dict:
    with pool.connection() as conn:
        row = conn.execute(
            """
            INSERT INTO products (name, description, price_cents)
            VALUES (%s, %s, %s)
            RETURNING id, name, description, price_cents
            """,
            (payload.name, payload.description, payload.price_cents),
        ).fetchone()
    return row
```

=== FILE: requirements.txt ===

```text
# Exact pins. Re-verify against current advisories before each release:
#   pip-audit -r requirements.txt
# For hash-verified installs: pip-compile --generate-hashes, then
#   pip install --require-hashes -r requirements.txt
fastapi==0.116.1
starlette==0.47.2
pydantic==2.11.7
pydantic-core==2.33.2
typing-extensions==4.14.1
typing-inspection==0.4.1
annotated-types==0.7.0
uvicorn==0.35.0
click==8.2.1
h11==0.16.0
anyio==4.9.0
idna==3.10
sniffio==1.3.1
psycopg[binary]==3.2.9
psycopg-pool==3.2.6
```

=== FILE: Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7

# Pin the base image by digest in production, e.g.:
#   FROM python:3.12.8-slim-bookworm@sha256:<digest>
FROM python:3.12.8-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt


FROM python:3.12.8-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Dedicated non-root user with a fixed numeric UID/GID.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
        --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY app/ ./app/

USER 10001:10001

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/livez', timeout=3).read()"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header"]
```

=== FILE: .dockerignore ===

```text
.git
.gitignore
**/__pycache__
**/*.pyc
.env
*.env
k8s/
tests/
.pytest_cache
```

=== FILE: k8s/deployment.yaml ===

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: products-api
  namespace: products
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
spec:
  replicas: 2
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app.kubernetes.io/name: products-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app.kubernetes.io/name: products-api
        app.kubernetes.io/part-of: products
    spec:
      serviceAccountName: products-api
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
          # Use an immutable, versioned tag or digest. Never "latest".
          image: registry.example.com/products/products-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8080
              protocol: TCP
          env:
            - name: DB_HOST
              value: postgresql.database.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: products
            - name: DB_SSLMODE
              value: require
            - name: LOG_LEVEL
              value: INFO
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: password
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
            seccompProfile:
              type: RuntimeDefault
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
              path: /livez
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
```

=== FILE: k8s/service.yaml ===

```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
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

=== FILE: k8s/networkpolicy.yaml ===

```yaml
# ---------------------------------------------------------------------------
# Products namespace: deny everything by default, then allow explicit flows.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: products
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# Only pods explicitly labeled as authorized clients may reach the API on 8080.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-ingress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              products-api-client: "true"
      ports:
        - protocol: TCP
          port: 8080
---
# API may resolve DNS and reach PostgreSQL only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-egress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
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
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: database
          podSelector:
            matchLabels:
              app.kubernetes.io/name: postgresql
      ports:
        - protocol: TCP
          port: 5432
---
# ---------------------------------------------------------------------------
# Database namespace: deny by default; PostgreSQL accepts connections only
# from the products-api pods in the products namespace.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: database
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgresql-ingress-from-products-api
  namespace: database
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: postgresql
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: products
          podSelector:
            matchLabels:
              app.kubernetes.io/name: products-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: k8s/create-db-secret.sh ===

```bash
#!/usr/bin/env bash
# Creates/updates the Secret consumed by the Deployment. No secret values are
# stored in git. The password is read interactively (no echo) and never
# written to disk or shell history.
set -euo pipefail

NAMESPACE="${NAMESPACE:-products}"
: "${DB_USER:?Set DB_USER to the application database role}"

read -rsp "Database password for ${DB_USER}: " DB_PASSWORD
echo

kubectl -n "${NAMESPACE}" create secret generic products-db \
  --from-literal=username="${DB_USER}" \
  --from-literal=password="${DB_PASSWORD}" \
  --dry-run=client -o yaml | kubectl apply -f -

unset DB_PASSWORD
```

---

### Deployment notes

- **Build and scan:** `docker build -t registry.example.com/products/products-api:1.0.0 .` then run `trivy image` (or equivalent) and `pip-audit -r requirements.txt` in CI. Pinned versions reflect advisories known at authoring time; re-check before release.
- **Namespaces:** create `products` and `database` namespaces. Label the `database` namespace so the policies match (`kubernetes.io/metadata.name` is set automatically).
- **Database:** the PostgreSQL workload is assumed to exist with label `app.kubernetes.io/name: postgresql`. A managed database works too; adjust the egress CIDR or use an egress rule to its IP range.
- **Authorized clients:** only pods labeled `products-api-client: "true"` in the `products` namespace can call the API. Label your gateway or frontend pods accordingly.
- **Secrets in production:** prefer External Secrets Operator or Sealed Secrets over manual creation.
- **Probes:** kubelet probe traffic is typically permitted by CNIs regardless of NetworkPolicy. Confirm this for your CNI.