**=== FILE: app/main.py ===**
```python
import os
from typing import AsyncGenerator

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Column, Float, Integer, String
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

# ----------------------------------------------------------------------
# Database configuration
# ----------------------------------------------------------------------
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres-service:5432/postgres",
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

Base = declarative_base()


# ----------------------------------------------------------------------
# ORM model
# ----------------------------------------------------------------------
class Product(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False, index=True)
    description = Column(String, nullable=True)
    price = Column(Float, nullable=False)


# ----------------------------------------------------------------------
# Pydantic schemas
# ----------------------------------------------------------------------
class ProductCreate(BaseModel):
    name: str = Field(..., example="Apple iPhone 15")
    description: str | None = Field(None, example="Latest model smartphone")
    price: float = Field(..., gt=0, example=999.99)


class ProductRead(BaseModel):
    id: int
    name: str
    description: str | None
    price: float

    class Config:
        orm_mode = True


# ----------------------------------------------------------------------
# Dependency
# ----------------------------------------------------------------------
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Product Service", version="0.1.0")


@app.on_event("startup")
async def on_startup():
    """Create tables on startup (only for demo/dev)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ----------------------------------------------------------------------
# CRUD operations
# ----------------------------------------------------------------------
async def create_product(db: AsyncSession, product_in: ProductCreate) -> Product:
    new_product = Product(**product_in.dict())
    db.add(new_product)
    await db.commit()
    await db.refresh(new_product)
    return new_product


async def get_product(db: AsyncSession, product_id: int) -> Product | None:
    result = await db.get(Product, product_id)
    return result


# ----------------------------------------------------------------------
# API endpoints
# ----------------------------------------------------------------------
@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new product",
)
async def create_product_endpoint(
    product: ProductCreate, db: AsyncSession = Depends(get_db)
):
    created = await create_product(db, product)
    return created


@app.get(
    "/products/{product_id}",
    response_model=ProductRead,
    summary="Retrieve a product by its ID",
)
async def read_product_endpoint(product_id: int, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, product_id)
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product with id {product_id} not found",
        )
    return product
```

**=== FILE: requirements.txt ===**
```txt
fastapi
uvicorn[standard]
SQLAlchemy[asyncio]
asyncpg
pydantic
```

**=== FILE: Dockerfile ===**
```dockerfile
# Use a lightweight Python image
FROM python:3.11-slim

# Set working directory
WORKDIR /app

# Install system dependencies (if any)
# (none needed for this minimal example)

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app ./app

# Expose the port FastAPI will run on
EXPOSE 80

# Command to run the service
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

**=== FILE: k8s/deployment.yaml ===**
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
          image: yourdockerhubusername/product-service:latest   # <-- replace with your image
          ports:
            - containerPort: 80
          env:
            - name: DATABASE_URL
              value: "postgresql+asyncpg://postgres:postgres@postgres-service:5432/postgres"
          resources:
            limits:
              cpu: "500m"
              memory: "256Mi"
          readinessProbe:
            httpGet:
              path: /docs
              port: 80
            initialDelaySeconds: 5
            periodSeconds: 10
```

**=== FILE: k8s/service.yaml ===**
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

**=== FILE: k8s/postgres-deployment.yaml ===**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  labels:
    app: postgres
spec:
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      containers:
        - name: postgres
          image: postgres:15-alpine
          env:
            - name: POSTGRES_USER
              value: "postgres"
            - name: POSTGRES_PASSWORD
              value: "postgres"
            - name: POSTGRES_DB
              value: "postgres"
          ports:
            - containerPort: 5432
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
      volumes:
        - name: pgdata
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: postgres-service
  labels:
    app: postgres
spec:
  selector:
    app: postgres
  ports:
    - protocol: TCP
      port: 5432
      targetPort: 5432
  type: ClusterIP
```

*All files are clearly delimited as requested. Adjust the Docker image name (`yourdockerhubusername/product-service:latest`) and any environment variables as needed for your deployment.*