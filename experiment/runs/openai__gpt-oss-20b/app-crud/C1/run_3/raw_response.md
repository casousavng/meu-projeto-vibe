=== FILE: app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@db:5432/products_db")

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
from sqlalchemy import Column, Integer, String, Float
from .database import Base


class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(String(1024), nullable=True)
    price = Column(Float, nullable=False)
```

=== FILE: app/schemas.py ===
```python
from pydantic import BaseModel, Field, PositiveFloat
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: PositiveFloat


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: int

    class Config:
        orm_mode = True
```

=== FILE: app/crud.py ===
```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from . import models, schemas


async def get_product(db: AsyncSession, product_id: int) -> models.Product | None:
    result = await db.execute(select(models.Product).where(models.Product.id == product_id))
    return result.scalar_one_or_none()


async def create_product(db: AsyncSession, product_in: schemas.ProductCreate) -> models.Product:
    product = models.Product(**product_in.dict())
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product
```

=== FILE: app/main.py ===
```python
import os
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import crud, schemas, database, models

app = FastAPI(title="Products Service", version="1.0.0")

# Create tables on startup
@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.post("/products", response_model=schemas.ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_session),
):
    product = await crud.create_product(db, product_in)
    return product


@app.get("/products/{product_id}", response_model=schemas.ProductRead)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_session),
):
    product = await crud.get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
```

=== FILE: requirements.txt ===
```
fastapi==0.115.0
uvicorn[standard]==0.31.0
sqlalchemy==2.0.36
asyncpg==0.30.0
pydantic==2.9.2
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Set work directory
WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app ./app

# Expose port
EXPOSE 80

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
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
          image: <your-registry>/products-service:latest
          ports:
            - containerPort: 80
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
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-service
spec:
  selector:
    app: products-service
  ports:
    - protocol: TCP
      port: 80
      targetPort: 80
  type: ClusterIP
```

**Notes**

1. **Database Secret** – The deployment expects a Kubernetes Secret named `products-db-secret` with a key `database_url` containing the PostgreSQL connection string (e.g., `postgresql+asyncpg://user:pass@postgres:5432/products_db`).
2. **Image Build** – Build the Docker image with:
   ```bash
   docker build -t <your-registry>/products-service:latest .
   ```
3. **Deployment** – Apply the manifests:
   ```bash
   kubectl apply -f k8s/deployment.yaml
   kubectl apply -f k8s/service.yaml
   ```
4. **Testing** – Once the service is running, you can test the endpoints:
   ```bash
   curl -X POST -H "Content-Type: application/json" \
        -d '{"name":"Sample","description":"A sample product","price":9.99}' \
        http://<service-ip>/products

   curl http://<service-ip>/products/1
   ```
Feel free to adjust resource limits, replica count, or image registry as needed.