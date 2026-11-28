Below are all the files you need. Each file is clearly marked with a header line and a fenced code block.

---

=== FILE: app/main.py ===
```python
import os
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel, Field, PositiveInt, condecimal
from sqlalchemy import Column, Integer, String, Numeric, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base, sessionmaker

# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres"
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
AsyncSessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)

Base = declarative_base()


# ----------------------------------------------------------------------
# Database model
# ----------------------------------------------------------------------
class ProductModel(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(String(1024), nullable=True)
    price = Column(Numeric(10, 2), nullable=False)


# ----------------------------------------------------------------------
# Pydantic schemas
# ----------------------------------------------------------------------
class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: condecimal(max_digits=10, decimal_places=2, gt=0)


class ProductCreate(ProductBase):
    pass


class Product(ProductBase):
    id: PositiveInt

    class Config:
        orm_mode = True


# ----------------------------------------------------------------------
# Dependency
# ----------------------------------------------------------------------
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Product Service", version="0.1.0")


@app.on_event("startup")
async def on_startup():
    # Create tables if they don't exist
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ----------------------------------------------------------------------
# CRUD operations
# ----------------------------------------------------------------------
async def get_product(db: AsyncSession, product_id: int) -> Optional[ProductModel]:
    result = await db.execute(
        text("SELECT * FROM products WHERE id = :id").bindparams(id=product_id)
    )
    return result.first()._mapping if result.first() else None


async def create_product(db: AsyncSession, product: ProductCreate) -> ProductModel:
    db_product = ProductModel(**product.dict())
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return db_product


# ----------------------------------------------------------------------
# API endpoints
# ----------------------------------------------------------------------
@app.get("/products/{product_id}", response_model=Product)
async def read_product(product_id: int, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    # Convert the row mapping to a ProductModel instance for Pydantic conversion
    product_obj = ProductModel(**product)
    return product_obj


@app.post("/products", response_model=Product, status_code=201)
async def create_new_product(product: ProductCreate, db: AsyncSession = Depends(get_db)):
    db_product = await create_product(db, product)
    return db_product
```

---

=== FILE: requirements.txt ===
```txt
fastapi==0.110.0
uvicorn[standard]==0.29.0
SQLAlchemy==2.0.27
asyncpg==0.29.0
pydantic==2.6.3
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
COPY --chown=appuser:appuser requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code.
COPY --chown=appuser:appuser . .

# Switch to non-root user.
USER appuser

# Expose the port FastAPI will run on.
EXPOSE 80

# Run the application.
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
          image: your-registry/product-service:latest   # <-- replace with your image
          ports:
            - containerPort: 80
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: postgres-secret
                  key: DATABASE_URL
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

**Notes**

1. **Database connection** – The service expects a `DATABASE_URL` environment variable in the form  
   `postgresql+asyncpg://<user>:<password>@<host>:<port>/<db>`.  
   In the Kubernetes example we pull it from a secret named `postgres-secret`. Create that secret with:

   ```bash
   kubectl create secret generic postgres-secret \
     --from-literal=DATABASE_URL=postgresql+asyncpg://postgres:postgres@postgres:5432/postgres
   ```

2. **Health endpoint** – The readiness probe checks `/docs` (FastAPI’s automatic Swagger UI). You can add a dedicated `/healthz` endpoint if desired.

3. **Image** – Replace `your-registry/product-service:latest` with the actual container registry and tag where you push the Docker image built from the provided `Dockerfile`.

4. **Running locally** – To test locally without Kubernetes, you can run:

   ```bash
   docker build -t product-service .
   docker run -e DATABASE_URL=postgresql+asyncpg://postgres:postgres@host.docker.internal:5432/postgres -p 80:80 product-service
   ```

   Ensure you have a PostgreSQL instance reachable at the supplied URL.