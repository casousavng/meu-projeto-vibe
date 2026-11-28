Below are all the files you need. Each file is clearly delimited with a header line and a fenced code block.

---

=== FILE: app/__init__.py ===
```python
# This file can be left empty or used for package initialization.
```

---

=== FILE: app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres"
)

engine: AsyncEngine = create_async_engine(
    DATABASE_URL,
    echo=False,
    future=True,
)

AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

# Dependency for FastAPI routes
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session
```

---

=== FILE: app/models.py ===
```python
from sqlalchemy import Column, Integer, String, Text, Numeric
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    price = Column(Numeric(10, 2), nullable=False)
```

---

=== FILE: app/schemas.py ===
```python
from pydantic import BaseModel, Field
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = None
    price: float = Field(..., gt=0)


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: int

    class Config:
        orm_mode = True
```

---

=== FILE: app/crud.py ===
```python
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas


async def get_product(db: AsyncSession, product_id: int) -> models.Product | None:
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    return result.scalars().first()


async def create_product(db: AsyncSession, product_in: schemas.ProductCreate) -> models.Product:
    new_product = models.Product(**product_in.dict())
    db.add(new_product)
    await db.commit()
    await db.refresh(new_product)
    return new_product
```

---

=== FILE: app/main.py ===
```python
import uvicorn
from fastapi import FastAPI, HTTPException, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, schemas, crud, database

app = FastAPI(title="Product Service", version="0.1.0")


@app.on_event("startup")
async def on_startup():
    # Create tables if they don't exist
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.get("/products/{product_id}", response_model=schemas.ProductRead)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_db),
):
    product = await crud.get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


@app.post(
    "/products",
    response_model=schemas.ProductRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_db),
):
    product = await crud.create_product(db, product_in)
    return product


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=80, reload=True)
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
# Use the official lightweight Python image.
FROM python:3.11-slim

# Set environment variables.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install system dependencies.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root user.
RUN useradd -m appuser
WORKDIR /app
COPY --chown=appuser:appuser . /app

# Install Python dependencies.
RUN pip install --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Switch to non-root user.
USER appuser

# Expose the port FastAPI runs on.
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
          image: your-registry/product-service:latest   # <-- replace with your image reference
          ports:
            - containerPort: 80
          env:
            - name: DATABASE_URL
              value: "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres"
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

You can now:

1. Build the Docker image:  
   ```bash
   docker build -t your-registry/product-service:latest .
   ```

2. Push it to your container registry.

3. Apply the Kubernetes manifests:  
   ```bash
   kubectl apply -f k8s/deployment.yaml
   kubectl apply -f k8s/service.yaml
   ```

Make sure a PostgreSQL instance is reachable at the address specified in `DATABASE_URL` (e.g., via another Deployment/Service named `postgres`). Adjust the image name, replica count, and other settings as needed for your environment.