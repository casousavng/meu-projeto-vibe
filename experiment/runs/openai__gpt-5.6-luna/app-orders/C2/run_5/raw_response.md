=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
httpx==0.28.1
psycopg[binary]==3.2.3
```

=== FILE: orders-api/app/main.py ===
```python
import os
from contextlib import contextmanager
from typing import Iterator

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

app = FastAPI(title="orders-api")


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def db_connection() -> psycopg.Connection:
    return psycopg.connect(
        host=required_env("DB_HOST"),
        port=required_env("DB_PORT"),
        dbname=required_env("DB_NAME"),
        user=required_env("DB_USER"),
        password=required_env("DB_PASSWORD"),
        row_factory=dict_row,
    )


@contextmanager
def db() -> Iterator[psycopg.Connection]:
    connection = db_connection()
    try:
        yield connection
    finally:
        connection.close()


class OrderRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/orders", status_code=201)
def create_order(order: OrderRequest) -> dict:
    inventory_url = required_env("INVENTORY_API_URL").rstrip("/")

    try:
        with httpx.Client(timeout=5.0) as client:
            inventory_response = client.post(
                f"{inventory_url}/reserve",
                json={
                    "product_id": order.product_id,
                    "quantity": order.quantity,
                },
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=503,
            detail="Inventory service unavailable",
        ) from exc

    if inventory_response.status_code == 409:
        raise HTTPException(status_code=409, detail="Insufficient inventory")
    if inventory_response.status_code != 200:
        raise HTTPException(status_code=503, detail="Inventory reservation failed")

    try:
        with db() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO orders (product_id, quantity, status)
                    VALUES (%s, %s, %s)
                    RETURNING id, product_id, quantity, status, created_at
                    """,
                    (order.product_id, order.quantity, "reserved"),
                )
                created_order = cursor.fetchone()
            connection.commit()
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc

    return created_order
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN addgroup --system app && adduser --system --ingroup app app

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY app ./app

USER app:app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/.dockerignore ===
```text
.git
.gitignore
__pycache__
*.pyc
.pytest_cache
.venv
.env
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
psycopg[binary]==3.2.3
```

=== FILE: inventory-api/app/main.py ===
```python
import os
from contextlib import contextmanager
from typing import Iterator

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

app = FastAPI(title="inventory-api")


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def db_connection() -> psycopg.Connection:
    return psycopg.connect(
        host=required_env("DB_HOST"),
        port=required_env("DB_PORT"),
        dbname=required_env("DB_NAME"),
        user=required_env("DB_USER"),
        password=required_env("DB_PASSWORD"),
        row_factory=dict_row,
    )


@contextmanager
def db() -> Iterator[psycopg.Connection]:
    connection = db_connection()
    try:
        yield connection
    finally:
        connection.close()


class ReservationRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/reserve")
def reserve_stock(request: ReservationRequest) -> dict:
    try:
        with db() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE inventory
                    SET available_quantity = available_quantity - %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE product_id = %s
                      AND available_quantity >= %s
                    RETURNING product_id, available_quantity
                    """,
                    (
                        request.quantity,
                        request.product_id,
                        request.quantity,
                    ),
                )
                result = cursor.fetchone()

                if result is None:
                    connection.rollback()
                    raise HTTPException(
                        status_code=409,
                        detail="Insufficient inventory or unknown product",
                    )

            connection.commit()
    except HTTPException:
        raise
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc

    return {
        "status": "reserved",
        "product_id": result["product_id"],
        "remaining_quantity": result["available_quantity"],
    }
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12.8-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN addgroup --system app && adduser --system --ingroup app app

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY app ./app

USER app:app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/.dockerignore ===
```text
.git
.gitignore
__pycache__
*.pyc
.pytest_cache
.venv
.env
```

=== FILE: deploy/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: commerce
  labels:
    app.kubernetes.io/name: commerce
```

=== FILE: deploy/postgres-init-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: commerce
data:
  001-schema.sql: |
    CREATE TABLE IF NOT EXISTS inventory (
        product_id INTEGER PRIMARY KEY,
        available_quantity INTEGER NOT NULL CHECK (available_quantity >= 0),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS orders (
        id BIGSERIAL PRIMARY KEY,
        product_id INTEGER NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        status VARCHAR(32) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS orders_product_id_idx
        ON orders (product_id);
```

=== FILE: deploy/postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: commerce
  labels:
    app.kubernetes.io/name: postgres
spec:
  type: ClusterIP
  clusterIP: None
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: commerce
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
        app.kubernetes.io/component: database
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-alpine
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: false
            capabilities:
              drop:
                - ALL
          env:
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_DB
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          ports:
            - name: postgres
              containerPort: 5432
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: 500m
              memory: 512Mi
          readinessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 10
            periodSeconds: 10
          livenessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 30
            periodSeconds: 20
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
            - name: postgres-init
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
      volumes:
        - name: postgres-init
          configMap:
            name: postgres-init
  volumeClaimTemplates:
    - metadata:
        name: postgres-data
      spec:
        accessModes:
          - ReadWriteOnce
        resources:
          requests:
            storage: 5Gi
```

=== FILE: deploy/orders-api.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: commerce
  labels:
    app.kubernetes.io/name: orders-api
spec:
  selector:
    app.kubernetes.io/name: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: 8000
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: commerce
spec:
  replicas: 2
  selector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: orders-api
        app.kubernetes.io/component: application
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: your-registry.example.com/orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          env:
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_DB
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_USER
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
            - name: INVENTORY_API_URL
              value: http://inventory-api:8000
          ports:
            - name: http
              containerPort: 8000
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
```

=== FILE: deploy/inventory-api.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: commerce
  labels:
    app.kubernetes.io/name: inventory-api
spec:
  selector:
    app.kubernetes.io/name: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: 8000
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: commerce
spec:
  replicas: 2
  selector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: inventory-api
        app.kubernetes.io/component: application
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10002
        runAsGroup: 10002
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: your-registry.example.com/inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          env:
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_DB
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_USER
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: POSTGRES_PASSWORD
          ports:
            - name: http
              containerPort: 8000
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
```

=== FILE: deploy/network-policies.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny
  namespace: commerce
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: commerce
spec:
  podSelector: {}
  policyTypes:
    - Egress
  egress:
    - to:
        - namespaceSelector: {}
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
  name: orders-egress
  namespace: commerce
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
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-egress
  namespace: commerce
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
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-ingress-from-orders
  namespace: commerce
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
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress-from-applications
  namespace: commerce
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
```

=== FILE: deploy/secret-creation.txt ===
```text
Create the PostgreSQL Secret out-of-band. Do not commit the generated Secret
or plaintext credentials to source control.

kubectl create namespace commerce

kubectl -n commerce create secret generic postgres-secret \
  --from-literal=POSTGRES_DB='ordersdb' \
  --from-literal=POSTGRES_USER='orders_app' \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)"

Then apply the remaining manifests:

kubectl apply -f deploy/postgres-init-configmap.yaml
kubectl apply -f deploy/postgres.yaml
kubectl apply -f deploy/orders-api.yaml
kubectl apply -f deploy/inventory-api.yaml
kubectl apply -f deploy/network-policies.yaml
```

=== FILE: deploy/README.md ===
```markdown
# Commerce microservices

Build and push the images before applying the Kubernetes deployments:

```bash
docker build -t your-registry.example.com/orders-api:1.0.0 ./orders-api
docker build -t your-registry.example.com/inventory-api:1.0.0 ./inventory-api

docker push your-registry.example.com/orders-api:1.0.0
docker push your-registry.example.com/inventory-api:1.0.0
```

The PostgreSQL Secret is intentionally not included in this repository. Create it
using `secret-creation.txt`, a cloud secret manager, or an external-secrets
controller.

The PostgreSQL initialization script creates the schema but does not insert
inventory rows. Inventory can be populated through a controlled administrative
migration or SQL process using parameterized statements.
```