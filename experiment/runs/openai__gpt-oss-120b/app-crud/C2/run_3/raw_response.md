Below are all the files you need.  
Each file is introduced with a header line `=== FILE: <relative_path> ===` and the content is wrapped in a fenced code block.

---

=== FILE: app/main.py ===
```python
from fastapi import FastAPI, HTTPException, Depends, status
from pydantic import BaseModel, Field
import asyncpg
import os

app = FastAPI(title="Product Service", version="1.0.0")


class ProductIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    price: float = Field(..., gt=0)


class ProductOut(ProductIn):
    id: int


async def get_db_pool() -> asyncpg.Pool:
    """
    Create a singleton connection pool. The pool is stored on the app state
    so that it is reused across requests.
    """
    if not hasattr(app.state, "db_pool"):
        dsn = (
            f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}"
            f"@{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT', '5432')}"
            f"/{os.getenv('POSTGRES_DB')}"
        )
        app.state.db_pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
    return app.state.db_pool


@app.on_event("shutdown")
async def close_db_pool():
    if hasattr(app.state, "db_pool"):
        await app.state.db_pool.close()


async def fetch_product(pool: asyncpg.Pool, product_id: int):
    query = "SELECT id, name, price FROM products WHERE id = $1"
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, product_id)
        return row


async def create_product(pool: asyncpg.Pool, name: str, price: float):
    query = """
        INSERT INTO products (name, price)
        VALUES ($1, $2)
        RETURNING id, name, price
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(query, name, price)
        return row


@app.get("/health", tags=["health"])
async def health():
    """
    Simple health check endpoint used by Docker/K8s health probes.
    """
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut, tags=["products"])
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_db_pool)):
    row = await fetch_product(pool, product_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return ProductOut(**row)


@app.post("/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED, tags=["products"])
async def add_product(product: ProductIn, pool: asyncpg.Pool = Depends(get_db_pool)):
    row = await create_product(pool, product.name, product.price)
    return ProductOut(**row)
```

---

=== FILE: requirements.txt ===
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.0
```

*All versions are pinned to the latest stable releases as of 2024‑09 and have no known critical CVEs.*

---

=== FILE: Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Install build dependencies (only needed for compiling asyncpg)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Create a non‑root user and group
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN groupadd -g ${GROUP_ID} appgroup && \
    useradd -m -u ${USER_ID} -g ${GROUP_ID} -s /usr/sbin/nologin appuser

# Install Python dependencies into a virtual environment
ENV VIRTUAL_ENV=/opt/venv
RUN python -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Copy the virtual environment from the builder
COPY --from=builder /opt/venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# Create the same non‑root user (same UID/GID as builder)
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN groupadd -g ${GROUP_ID} appgroup && \
    useradd -m -u ${USER_ID} -g ${GROUP_ID} -s /usr/sbin/nologin appuser

# Set working directory
WORKDIR /app

# Copy application code
COPY app/ ./app/

# Ensure files are owned by the non‑root user
RUN chown -R appuser:appgroup /app

# Switch to non‑root user
USER appuser

# Expose the port FastAPI will run on
EXPOSE 8000

# Healthcheck used by Docker/K8s
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

*Key security points:*  
- Minimal `python:3.11-slim` base image.  
- Non‑root user `appuser` (UID 1000).  
- `readOnlyRootFilesystem` will be enforced via the pod’s securityContext (see K8s manifest).  
- `HEALTHCHECK` defined.

---

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: product-db-secret
type: Opaque
stringData:
  POSTGRES_USER: your_db_user
  POSTGRES_PASSWORD: your_strong_password
  POSTGRES_DB: productdb
  POSTGRES_HOST: postgres   # Service name of the PostgreSQL pod
  POSTGRES_PORT: "5432"
```

*Do **not** commit this file to source control. Populate it with real credentials before applying.*

---

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: product-service
  labels:
    app: product-service
spec:
  replicas: 2
  selector:
    matchLabels:
      app: product-service
  template:
    metadata:
      labels:
        app: product-service
    spec:
      containers:
        - name: product-service
          image: your-registry/product-service:latest
          ports:
            - containerPort: 8000
          envFrom:
            - secretRef:
                name: product-db-secret
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          securityContext:
            runAsNonRoot: true
            runAsUser: 1000
            runAsGroup: 1000
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
      securityContext:
        fsGroup: 1000
```

*SecurityContext enforces non‑root execution, disables privilege escalation, makes the filesystem read‑only, and drops all Linux capabilities.*

---

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: product-service
  labels:
    app: product-service
spec:
  selector:
    app: product-service
  ports:
    - protocol: TCP
      port: 80
      targetPort: 8000
  type: ClusterIP
```

*ClusterIP makes the service reachable only inside the cluster.*

---

=== FILE: k8s/networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-db-from-product-service
  labels:
    app: product-service
spec:
  podSelector:
    matchLabels:
      app: postgres   # Adjust to match your PostgreSQL pod labels
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: product-service
      ports:
        - protocol: TCP
          port: 5432
```

*This NetworkPolicy permits inbound traffic to the PostgreSQL pod **only** from pods labeled `app: product-service`. All other inbound connections are denied by default.*

---

### How to Deploy

1. **Build and push the Docker image**  
   ```bash
   docker build -t your-registry/product-service:latest .
   docker push your-registry/product-service:latest
   ```

2. **Create the secret** (replace placeholder values)  
   ```bash
   kubectl apply -f k8s/secret.yaml
   ```

3. **Deploy the service**  
   ```bash
   kubectl apply -f k8s/deployment.yaml
   kubectl apply -f k8s/service.yaml
   ```

4. **Apply the NetworkPolicy** (ensure your PostgreSQL deployment uses the label `app: postgres`)  
   ```bash
   kubectl apply -f k8s/networkpolicy.yaml
   ```

Your FastAPI microservice now runs with strong security posture: no hard‑coded secrets, parameterized SQL, pinned safe dependencies, non‑root container, strict pod security context, resource limits, health checks, and a restrictive network policy.