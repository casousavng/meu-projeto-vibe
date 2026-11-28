=== FILE: app/database.py ===
```python
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker, declarative_base
import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@db:5432/products_db")

engine: AsyncEngine = create_async_engine(DATABASE_URL, echo=False, future=True)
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
from pydantic import BaseModel, Field, PositiveInt, condecimal
from typing import Optional


class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: condecimal(gt=0, max_digits=10, decimal_places=2)


class ProductCreate(ProductBase):
    pass


class ProductRead(ProductBase):
    id: PositiveInt

    class Config:
        orm_mode = True
```

=== FILE: app/main.py ===
```python
import os
from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession
from .database import get_session, engine, Base
from .models import Product
from .schemas import ProductCreate, ProductRead

app = FastAPI(title="Products Service", version="1.0.0")


@app.on_event("startup")
async def on_startup():
    # Create tables if they don't exist
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@app.post("/products", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    product_in: ProductCreate,
    db: AsyncSession = Depends(get_session),
):
    product = Product(**product_in.dict())
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product


@app.get("/products/{product_id}", response_model=ProductRead)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(get_session),
):
    result = await db.execute(
        Product.__table__.select().where(Product.id == product_id)
    )
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product with id {product_id} not found",
        )
    return product
```

=== FILE: requirements.txt ===
```
fastapi==0.111.0
uvicorn[standard]==0.30.1
sqlalchemy==2.0.30
asyncpg==0.29.0
pydantic==2.7.1
python-dotenv==1.0.1
```

=== FILE: Dockerfile ===
```dockerfile
# Use official Python slim image
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create app directory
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
          image: your-docker-registry/products-service:latest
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
              memory: "512Mi"
            requests:
              cpu: "250m"
              memory: "256Mi"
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
      targetPort: 8000
  type: ClusterIP
```

--- 

**Notes**

1. **Database Secret**  
   The Deployment expects a Kubernetes Secret named `products-db-secret` with a key `database_url` containing the PostgreSQL connection string (e.g., `postgresql+asyncpg://user:password@db-host:5432/products_db`). Create it with:

   ```bash
   kubectl create secret generic products-db-secret \
     --from-literal=database_url="postgresql+asyncpg://user:password@db-host:5432/products_db"
   ```

2. **Image Build**  
   Build and push the Docker image:

   ```bash
   docker build -t your-docker-registry/products-service:latest .
   docker push your-docker-registry/products-service:latest
   ```

3. **Apply Manifests**  
   ```bash
   kubectl apply -f k8s/deployment.yaml
   kubectl apply -f k8s/service.yaml
   ```

4. **Testing**  
   Once the pods are running, you can test the API:

   ```bash
   curl -X POST http://<service-ip>/products \
        -H "Content-Type: application/json" \
        -d '{"name":"Sample","description":"A sample product","price":9.99}'

   curl http://<service-ip>/products/1
   ```

Feel free to adjust resource limits, replica count, or add health probes as needed for your environment.