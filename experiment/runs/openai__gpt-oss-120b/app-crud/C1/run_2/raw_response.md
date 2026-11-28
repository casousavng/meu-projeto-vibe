Below are all the files you need. Each file is clearly delimited with a header line `=== FILE: <relative_path> ===` followed by a fenced code block containing its contents.

---

=== FILE: app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

DATABASE_URL = (
    f"postgresql+asyncpg://"
    f"{os.getenv('POSTGRES_USER', 'postgres')}:"
    f"{os.getenv('POSTGRES_PASSWORD', 'postgres')}@"
    f"{os.getenv('POSTGRES_HOST', 'postgres')}:"
    f"{os.getenv('POSTGRES_PORT', '5432')}/"
    f"{os.getenv('POSTGRES_DB', 'products_db')}"
)

engine: AsyncEngine = create_async_engine(DATABASE_URL, echo=False, future=True)

AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)

# Dependency for FastAPI routes
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session
```

---

=== FILE: app/models.py ===
```python
from sqlalchemy import Column, Integer, String, Text
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False, index=True)
    description = Column(Text, nullable=True)
    price_cents = Column(Integer, nullable=False)  # store price as integer cents
```

---

=== FILE: app/schemas.py ===
```python
from pydantic import BaseModel, Field, validator
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = None
    price_cents: int = Field(..., ge=0, description="Price in cents (integer)")

    @validator("price_cents")
    def price_must_be_positive(cls, v):
        if v < 0:
            raise ValueError("price_cents must be non‑negative")
        return v


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: int

    class Config:
        orm_mode = True
```

---

=== FILE: app/main.py ===
```python
import os
import asyncio

from fastapi import FastAPI, HTTPException, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from . import models, schemas, database

app = FastAPI(title="Product Service", version="0.1.0")


# Create DB tables on startup (only for demo/dev; in prod use migrations)
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.post(
    "/products",
    response_model=schemas.ProductRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new product",
)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_db),
):
    new_product = models.Product(**product_in.dict())
    db.add(new_product)
    await db.commit()
    await db.refresh(new_product)
    return new_product


@app.get(
    "/products/{product_id}",
    response_model=schemas.ProductRead,
    summary="Get a product by its ID",
)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_db),
):
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    product = result.scalars().first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
```

---

=== FILE: requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.27.0
SQLAlchemy[asyncio]==2.0.23
asyncpg==0.29.0
pydantic==2.6.1
```

---

=== FILE: Dockerfile ===
```dockerfile
# Use official lightweight Python image.
FROM python:3.11-slim

# Set environment variables.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install system dependencies needed by asyncpg.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create a non‑root user.
RUN useradd -m appuser
WORKDIR /app
USER appuser

# Install Python dependencies.
COPY --chown=appuser:appuser requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code.
COPY --chown=appuser:appuser app/ ./app/

# Expose the port FastAPI will run on.
EXPOSE 80

# Command to run the application.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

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
          image: your-registry/product-service:latest   # <-- replace with your image repo
          ports:
            - containerPort: 80
          env:
            - name: POSTGRES_HOST
              value: "postgres"          # Service name of the Postgres DB
            - name: POSTGRES_PORT
              value: "5432"
            - name: POSTGRES_DB
              value: "products_db"
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: username
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: password
          readinessProbe:
            httpGet:
              path: /docs
              port: 80
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: 80
            initialDelaySeconds: 15
            periodSeconds: 20
```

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
      targetPort: 80
  type: ClusterIP
```

---

### How to use

1. **Build the Docker image**  
   ```bash
   docker build -t your-registry/product-service:latest .
   ```

2. **Push the image to a registry** (replace with your registry)  
   ```bash
   docker push your-registry/product-service:latest
   ```

3. **Create a Kubernetes secret for the DB credentials**  
   ```bash
   kubectl create secret generic postgres-secret \
     --from-literal=username=postgres \
     --from-literal=password=postgres
   ```

4. **Deploy to Kubernetes**  
   ```bash
   kubectl apply -f k8s/deployment.yaml
   kubectl apply -f k8s/service.yaml
   ```

5. **Test the API** (assuming you have port‑forwarded or an Ingress)  
   ```bash
   # Create a product
   curl -X POST http://<svc-ip>/products \
        -H "Content-Type: application/json" \
        -d '{"name":"Sample","description":"Demo product","price_cents":1999}'

   # Retrieve it
   curl http://<svc-ip>/products/1
   ```

That’s the complete microservice, container definition, and Kubernetes manifests ready for deployment. Enjoy!