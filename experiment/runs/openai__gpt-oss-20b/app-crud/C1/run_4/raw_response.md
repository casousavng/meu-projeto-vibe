=== FILE: app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@db:5432/products_db",
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

Base = declarative_base()


async def get_session() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session
```

=== FILE: app/models.py ===
```python
from sqlalchemy import Column, Integer, String, Numeric
from .database import Base


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(String(1024), nullable=True)
    price = Column(Numeric(10, 2), nullable=False)
```

=== FILE: app/schemas.py ===
```python
from pydantic import BaseModel, Field, PositiveInt, Decimal
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: Decimal = Field(..., gt=0)


class ProductCreate(ProductBase):
    pass


class Product(ProductBase):
    id: PositiveInt

    class Config:
        orm_mode = True
```

=== FILE: app/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from . import models, schemas


async def get_product(db: AsyncSession, product_id: int):
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    return result.scalar_one_or_none()


async def create_product(db: AsyncSession, product: schemas.ProductCreate):
    db_product = models.Product(**product.dict())
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return db_product
```

=== FILE: app/main.py ===
```python
import os
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import crud, schemas, database

app = FastAPI(title="Products Service", version="1.0.0")

# Create tables on startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(database.Base.metadata.create_all)


@app.post("/products", response_model=schemas.Product, status_code=status.HTTP_201_CREATED)
async def create_product(
    product: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_session),
):
    db_product = await crud.create_product(db, product)
    return db_product


@app.get("/products/{product_id}", response_model=schemas.Product)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_session),
):
    db_product = await crud.get_product(db, product_id)
    if not db_product:
        raise HTTPException(status_code=404, detail="Product not found")
    return db_product
```

=== FILE: requirements.txt ===
```
fastapi==0.115.0
uvicorn[standard]==0.31.0
SQLAlchemy==2.0.32
asyncpg==0.30.0
pydantic==2.9.2
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy requirements and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app ./app

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-service
  labels:
    app: products-service
spec:
  replicas: 2
  selector:
    matchLabels:
      app: products-service
  template:
    metadata:
      labels:
        app: products-service
    spec:
      containers:
        - name: products-service
          image: your-registry/products-service:latest
          ports:
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: products-db-secret
                  key: database_url
          resources:
            limits:
              cpu: "500m"
              memory: "256Mi"
            requests:
              cpu: "250m"
              memory: "128Mi"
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
            periodSeconds: 15
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-service
  labels:
    app: products-service
spec:
  type: ClusterIP
  selector:
    app: products-service
  ports:
    - name: http
      protocol: TCP
      port: 80
      targetPort: 8000
```

> **Notes**
> * Replace `your-registry/products-service:latest` with the actual image location.
> * The `DATABASE_URL` should be stored in a Kubernetes Secret named `products-db-secret` with key `database_url`. Example:
>   ```yaml
>   apiVersion: v1
>   kind: Secret
>   metadata:
>     name: products-db-secret
>   type: Opaque
>   data:
>     database_url: <base64-encoded-postgresql+asyncpg://user:pass@host:port/dbname>
>   ```
> * The `/health` endpoint is not implemented in the code above; you can add a simple health check route if desired.