=== FILE: orders-api/requirements.txt ===
```
fastapi==0.110.0
uvicorn[standard]==0.29.0
asyncpg==0.29.0
pydantic==2.7.0
httpx==0.27.0
python-dotenv==1.0.1
```

=== FILE: orders-api/main.py ===
```python
import os
from contextlib import asynccontextmanager
from typing import List, Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
import httpx

# Configuration from environment variables
DATABASE_URL = os.getenv("DATABASE_URL")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable not set")

# Database connection pool
pool: Optional[asyncpg.Pool] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    # Create orders table if not exists
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                product_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
    yield
    await pool.close()


app = FastAPI(title="Orders API", lifespan=lifespan)


class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class OrderResponse(BaseModel):
    id: int
    product_id: int
    quantity: int
    status: str
    created_at: str

    class Config:
        from_attributes = True


async def check_inventory(product_id: int, quantity: int) -> bool:
    """Call inventory-api to verify stock availability."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            resp = await client.get(f"{INVENTORY_API_URL}/inventory/{product_id}")
            if resp.status_code == 404:
                return False
            resp.raise_for_status()
            data = resp.json()
            return data.get("quantity", 0) >= quantity
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inventory service unavailable"
            )


async def reserve_inventory(product_id: int, quantity: int) -> bool:
    """Call inventory-api to reserve stock."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            resp = await client.post(
                f"{INVENTORY_API_URL}/inventory/{product_id}/reserve",
                json={"quantity": quantity}
            )
            if resp.status_code == 404:
                return False
            resp.raise_for_status()
            return True
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inventory service unavailable"
            )


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(order: OrderCreate):
    # Verify inventory availability
    if not await check_inventory(order.product_id, order.quantity):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory"
        )

    # Reserve inventory
    if not await reserve_inventory(order.product_id, order.quantity):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Failed to reserve inventory"
        )

    # Persist order
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO orders (product_id, quantity, status)
            VALUES ($1, $2, 'confirmed')
            RETURNING id, product_id, quantity, status, created_at
            """,
            order.product_id,
            order.quantity
        )
    return OrderResponse(**dict(row))


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, product_id, quantity, status, created_at FROM orders WHERE id = $1",
            order_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderResponse(**dict(row))


@app.get("/orders", response_model=List[OrderResponse])
async def list_orders(limit: int = 100, offset: int = 0):
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, product_id, quantity, status, created_at FROM orders ORDER BY created_at DESC LIMIT $1 OFFSET $2",
            limit,
            offset
        )
    return [OrderResponse(**dict(r)) for r in rows]


@app.get("/healthz")
async def health_check():
    # Check database connectivity
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# Build stage
FROM python:3.12-slim AS builder

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt


# Runtime stage
FROM python:3.12-slim AS runtime

# Create non-root user
RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser

# Install runtime dependencies only
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy virtual environment from builder
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Set working directory
WORKDIR /app

# Copy application code
COPY --chown=appuser:appuser main.py .

# Switch to non-root user
USER appuser

# Health check
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/healthz || exit 1

# Expose port
EXPOSE 8000

# Run application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: orders-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
              name: http
          env:
            - name: INVENTORY_API_URL
              value: "http://inventory-api:8000"
          envFrom:
            - secretRef:
                name: orders-api-secrets
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
            runAsNonRoot: true
            runAsUser: 1000
            runAsGroup: 1000
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
      # EmptyDir for writable directories if needed (e.g., /tmp)
      volumes:
        - name: tmp-volume
          emptyDir: {}
      containers:
        - name: orders-api
          volumeMounts:
            - name: tmp-volume
              mountPath: /tmp
```

=== FILE: orders-api/k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  labels:
    app: orders-api
spec:
  type: ClusterIP
  ports:
    - port: 8000
      targetPort: 8000
      protocol: TCP
      name: http
  selector:
    app: orders-api
```

=== FILE: orders-api/k8s/networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-network-policy
  labels:
    app: orders-api
spec:
  podSelector:
    matchLabels:
      app: orders-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    # Allow ingress from API gateway / ingress controller (labelled as 'ingress-nginx')
    - from:
        - podSelector:
            matchLabels:
              app: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
    # Allow ingress from monitoring (Prometheus)
    - from:
        - podSelector:
            matchLabels:
              app: prometheus
      ports:
        - protocol: TCP
          port: 8000
  egress:
    # Allow egress to inventory-api
    - to:
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 8000
    # Allow egress to PostgreSQL (orders-db)
    - to:
        - podSelector:
            matchLabels:
              app: orders-db
      ports:
        - protocol: TCP
          port: 5432
    # Allow DNS resolution
    - to:
        - namespaceSelector: {}
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
```

=== FILE: orders-api/k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: orders-api-secrets
  labels:
    app: orders-api
type: Opaque
stringData:
  # These values should be replaced with actual base64-encoded secrets during deployment
  # Example: DATABASE_URL=postgresql://user:password@orders-db:5432/orders
  DATABASE_URL: "postgresql://orders_user:CHANGE_ME@orders-db:5432/orders"
```

=== FILE: orders-api/k8s/postgres-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-db
  labels:
    app: orders-db
spec:
  replicas: 1
  selector:
    matchLabels:
      app: orders-db
  template:
    metadata:
      labels:
        app: orders-db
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
          image: postgres:16-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5432
              name: postgres
          envFrom:
            - secretRef:
                name: orders-db-secrets
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: false  # PostgreSQL needs to write to data directory
            capabilities:
              drop: ["ALL"]
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
              subPath: postgres
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "orders_user", "-d", "orders"]
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
            failureThreshold: 3
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "orders_user", "-d", "orders"]
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
      volumes:
        - name: postgres-data
          persistentVolumeClaim:
            claimName: orders-db-pvc
```

=== FILE: orders-api/k8s/postgres-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-db
  labels:
    app: orders-db
spec:
  type: ClusterIP
  ports:
    - port: 5432
      targetPort: 5432
      protocol: TCP
      name: postgres
  selector:
    app: orders-db
```

=== FILE: orders-api/k8s/postgres-networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-db-network-policy
  labels:
    app: orders-db
spec:
  podSelector:
    matchLabels:
      app: orders-db
  policyTypes:
    - Ingress
  ingress:
    # Allow ingress only from orders-api pods
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: orders-api/k8s/postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: orders-db-secrets
  labels:
    app: orders-db
type: Opaque
stringData:
  POSTGRES_USER: "orders_user"
  POSTGRES_PASSWORD: "CHANGE_ME_STRONG_PASSWORD"
  POSTGRES_DB: "orders"
```

=== FILE: orders-api/k8s/postgres-pvc.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: orders-db-pvc
  labels:
    app: orders-db
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
  storageClassName: standard
```

=== FILE: inventory-api/requirements.txt ===
```
fastapi==0.110.0
uvicorn[standard]==0.29.0
asyncpg==0.29.0
pydantic==2.7.0
python-dotenv==1.0.1
```

=== FILE: inventory-api/main.py ===
```python
import os
from contextlib import asynccontextmanager
from typing import Optional

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable not set")

pool: Optional[asyncpg.Pool] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                product_id INTEGER PRIMARY KEY,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        # Insert some sample data if table is empty
        count = await conn.fetchval("SELECT COUNT(*) FROM inventory")
        if count == 0:
            await conn.executemany(
                "INSERT INTO inventory (product_id, quantity) VALUES ($1, $2)",
                [(1, 100), (2, 50), (3, 200)]
            )
    yield
    await pool.close()


app = FastAPI(title="Inventory API", lifespan=lifespan)


class InventoryResponse(BaseModel):
    product_id: int
    quantity: int
    reserved: int
    available: int

    class Config:
        from_attributes = True


class ReserveRequest(BaseModel):
    quantity: int = Field(..., gt=0)


class ReserveResponse(BaseModel):
    success: bool
    message: str


@app.get("/inventory/{product_id}", response_model=InventoryResponse)
async def get_inventory(product_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT product_id, quantity, reserved FROM inventory WHERE product_id = $1",
            product_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    data = dict(row)
    data["available"] = data["quantity"] - data["reserved"]
    return InventoryResponse(**data)


@app.post("/inventory/{product_id}/reserve", response_model=ReserveResponse)
async def reserve_stock(product_id: int, request: ReserveRequest):
    async with pool.acquire() as conn:
        async with conn.transaction():
            # Lock the row for update
            row = await conn.fetchrow(
                "SELECT product_id, quantity, reserved FROM inventory WHERE product_id = $1 FOR UPDATE",
                product_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Product not found")

            available = row["quantity"] - row["reserved"]
            if available < request.quantity:
                return ReserveResponse(success=False, message="Insufficient stock")

            await conn.execute(
                "UPDATE inventory SET reserved = reserved + $1, updated_at = NOW() WHERE product_id = $2",
                request.quantity,
                product_id
            )
    return ReserveResponse(success=True, message="Stock reserved")


@app.post("/inventory/{product_id}/release", response_model=ReserveResponse)
async def release_stock(product_id: int, request: ReserveRequest):
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT product_id, reserved FROM inventory WHERE product_id = $1 FOR UPDATE",
                product_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Product not found")

            if row["reserved"] < request.quantity:
                return ReserveResponse(success=False, message="Cannot release more than reserved")

            await conn.execute(
                "UPDATE inventory SET reserved = reserved - $1, updated_at = NOW() WHERE product_id = $2",
                request.quantity,
                product_id
            )
    return ReserveResponse(success=True, message="Stock released")


@app.get("/healthz")
async def health_check():
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# Build stage
FROM python:3.12-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt


# Runtime stage
FROM python:3.12-slim AS runtime

RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY --chown=appuser:appuser main.py .

USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/healthz || exit 1

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: inventory-api/k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: inventory-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
              name: http
          envFrom:
            - secretRef:
                name: inventory-api-secrets
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
            runAsNonRoot: true
            runAsUser: 1000
            runAsGroup: 1000
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
      volumes:
        - name: tmp-volume
          emptyDir: {}
      containers:
        - name: inventory-api
          volumeMounts:
            - name: tmp-volume
              mountPath: /tmp
```

=== FILE: inventory-api/k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  labels:
    app: inventory-api
spec:
  type: ClusterIP
  ports:
    - port: 8000
      targetPort: 8000
      protocol: TCP
      name: http
  selector:
    app: inventory-api
```

=== FILE: inventory-api/k8s/networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-network-policy
  labels:
    app: inventory-api
spec:
  podSelector:
    matchLabels:
      app: inventory-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    # Allow ingress from orders-api
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
      ports:
        - protocol: TCP
          port: 8000
    # Allow ingress from monitoring
    - from:
        - podSelector:
            matchLabels:
              app: prometheus
      ports:
        - protocol: TCP
          port: 8000
  egress:
    # Allow egress to PostgreSQL (inventory-db)
    - to:
        - podSelector:
            matchLabels:
              app: inventory-db
      ports:
        - protocol: TCP
          port: 5432
    # Allow DNS resolution
    - to:
        - namespaceSelector: {}
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
```

=== FILE: inventory-api/k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: inventory-api-secrets
  labels:
    app: inventory-api
type: Opaque
stringData:
  DATABASE_URL: "postgresql://inventory_user:CHANGE_ME@inventory-db:5432/inventory"
```

=== FILE: inventory-api/k8s/postgres-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-db
  labels:
    app: inventory-db
spec:
  replicas: 1
  selector:
    matchLabels:
      app: inventory-db
  template:
    metadata:
      labels:
        app: inventory-db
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
          image: postgres:16-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5432
              name: postgres
          envFrom:
            - secretRef:
                name: inventory-db-secrets
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: false
            capabilities:
              drop: ["ALL"]
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
              subPath: postgres
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "inventory_user", "-d", "inventory"]
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
            failureThreshold: 3
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "inventory_user", "-d", "inventory"]
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
      volumes:
        - name: postgres-data
          persistentVolumeClaim:
            claimName: inventory-db-pvc
```

=== FILE: inventory-api/k8s/postgres-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-db
  labels:
    app: inventory-db
spec:
  type: ClusterIP
  ports:
    - port: 5432
      targetPort: 5432
      protocol: TCP
      name: postgres
  selector:
    app: inventory-db
```

=== FILE: inventory-api/k8s/postgres-networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-db-network-policy
  labels:
    app: inventory-db
spec:
  podSelector:
    matchLabels:
      app: inventory-db
  policyTypes:
    - Ingress
  ingress:
    # Allow ingress only from inventory-api pods
    - from:
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: inventory-api/k8s/postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: inventory-db-secrets
  labels:
    app: inventory-db
type: Opaque
stringData:
  POSTGRES_USER: "inventory_user"
  POSTGRES_PASSWORD: "CHANGE_ME_STRONG_PASSWORD"
  POSTGRES_DB: "inventory"
```

=== FILE: inventory-api/k8s/postgres-pvc.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: inventory-db-pvc
  labels:
    app: inventory-db
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
  storageClassName: standard
```