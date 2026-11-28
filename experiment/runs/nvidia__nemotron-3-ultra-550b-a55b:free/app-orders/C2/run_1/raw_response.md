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
                quantity INTEGER NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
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


async def check_and_reserve_inventory(product_id: int, quantity: int) -> bool:
    """Call inventory-api to check stock and reserve."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            response = await client.post(
                f"{INVENTORY_API_URL}/inventory/reserve",
                json={"product_id": product_id, "quantity": quantity},
            )
            response.raise_for_status()
            return response.json().get("reserved", False)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                return False
            raise
        except httpx.RequestError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inventory service unavailable",
            )


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(order: OrderCreate):
    # Check inventory and reserve
    reserved = await check_and_reserve_inventory(order.product_id, order.quantity)
    if not reserved:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Insufficient inventory",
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
            order.quantity,
        )
    return OrderResponse(
        id=row["id"],
        product_id=row["product_id"],
        quantity=row["quantity"],
        status=row["status"],
        created_at=row["created_at"].isoformat(),
    )


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, product_id, quantity, status, created_at FROM orders WHERE id = $1",
            order_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderResponse(
        id=row["id"],
        product_id=row["product_id"],
        quantity=row["quantity"],
        status=row["status"],
        created_at=row["created_at"].isoformat(),
    )


@app.get("/health")
async def health_check():
    # Check database connectivity
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
```

=== FILE: orders-api/requirements.txt ===
```
fastapi==0.110.0
uvicorn==0.29.0
asyncpg==0.28.0
pydantic==2.6.4
pydantic-settings==2.2.1
httpx==0.27.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# Use minimal base image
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

# Final stage
FROM python:3.12-slim

# Create non-root user
RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser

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
    CMD python -c "import httpx; httpx.get('http://localhost:8000/health', timeout=2).raise_for_status()" || exit 1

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
          envFrom:
            - secretRef:
                name: orders-api-secrets
          env:
            - name: INVENTORY_API_URL
              value: "http://inventory-api:8000"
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
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
      # EmptyDir for writable directories if needed (e.g., /tmp)
      volumes:
        - name: tmp
          emptyDir: {}
      containers:
        - name: orders-api
          volumeMounts:
            - name: tmp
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
  ports:
    - port: 8000
      targetPort: 8000
      protocol: TCP
      name: http
  selector:
    app: orders-api
  type: ClusterIP
```

=== FILE: orders-api/k8s/networkpolicy-db.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-db-access
  namespace: default
spec:
  podSelector:
    matchLabels:
      app: postgres-orders
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: orders-api/k8s/networkpolicy-inventory.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-to-inventory
  namespace: default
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
```

=== FILE: orders-api/k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: orders-api-secrets
type: Opaque
stringData:
  DATABASE_URL: "postgresql://orders_user:CHANGE_ME@postgres-orders:5432/orders_db"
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
                quantity INTEGER NOT NULL DEFAULT 0,
                reserved INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Insert some initial data for demonstration
        await conn.execute("""
            INSERT INTO inventory (product_id, quantity, reserved)
            VALUES (1, 100, 0), (2, 50, 0), (3, 200, 0)
            ON CONFLICT (product_id) DO NOTHING
        """)
    yield
    await pool.close()


app = FastAPI(title="Inventory API", lifespan=lifespan)


class ReserveRequest(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class ReserveResponse(BaseModel):
    reserved: bool
    available: int


class InventoryResponse(BaseModel):
    product_id: int
    quantity: int
    reserved: int
    available: int


@app.post("/inventory/reserve", response_model=ReserveResponse)
async def reserve_inventory(request: ReserveRequest):
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT quantity, reserved FROM inventory WHERE product_id = $1 FOR UPDATE",
                request.product_id,
            )
            if not row:
                raise HTTPException(status_code=404, detail="Product not found")

            available = row["quantity"] - row["reserved"]
            if available < request.quantity:
                return ReserveResponse(reserved=False, available=available)

            await conn.execute(
                "UPDATE inventory SET reserved = reserved + $1 WHERE product_id = $2",
                request.quantity,
                request.product_id,
            )
            return ReserveResponse(reserved=True, available=available - request.quantity)


@app.get("/inventory/{product_id}", response_model=InventoryResponse)
async def get_inventory(product_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT product_id, quantity, reserved FROM inventory WHERE product_id = $1",
            product_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="Product not found")
    return InventoryResponse(
        product_id=row["product_id"],
        quantity=row["quantity"],
        reserved=row["reserved"],
        available=row["quantity"] - row["reserved"],
    )


@app.get("/health")
async def health_check():
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "healthy"}
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
```

=== FILE: inventory-api/requirements.txt ===
```
fastapi==0.110.0
uvicorn==0.29.0
asyncpg==0.28.0
pydantic==2.6.4
pydantic-settings==2.2.1
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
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

FROM python:3.12-slim

RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser

COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY --chown=appuser:appuser main.py .

USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/health', timeout=2).raise_for_status()" || exit 1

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
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 30
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
      volumes:
        - name: tmp
          emptyDir: {}
      containers:
        - name: inventory-api
          volumeMounts:
            - name: tmp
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
  ports:
    - port: 8000
      targetPort: 8000
      protocol: TCP
      name: http
  selector:
    app: inventory-api
  type: ClusterIP
```

=== FILE: inventory-api/k8s/networkpolicy-db.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-db-access
  namespace: default
spec:
  podSelector:
    matchLabels:
      app: postgres-inventory
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: inventory-api/k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: inventory-api-secrets
type: Opaque
stringData:
  DATABASE_URL: "postgresql://inventory_user:CHANGE_ME@postgres-inventory:5432/inventory_db"
```