=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
SQLAlchemy==2.0.36
psycopg[binary]==3.2.3
httpx==0.28.1
pydantic==2.10.4
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/database.py ===
```python
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://app:app@localhost:5432/app",
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

=== FILE: orders-api/app/models.py ===
```python
from datetime import datetime

from sqlalchemy import DateTime, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_email: Mapped[str] = mapped_column(String(320), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="confirmed")
    items: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
```

=== FILE: orders-api/app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=1000)


class OrderCreate(BaseModel):
    customer_email: EmailStr
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: int
    customer_email: EmailStr
    status: str
    items: list[OrderItem]
    created_at: datetime

    model_config = {"from_attributes": True}
```

=== FILE: orders-api/app/main.py ===
```python
import os

import httpx
from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import Order
from .schemas import OrderCreate, OrderResponse


INVENTORY_URL = os.getenv("INVENTORY_URL", "http://localhost:8001")

app = FastAPI(title="Orders API", version="1.0.0")


@app.on_event("startup")
def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
) -> Order:
    inventory_payload = {
        "items": [
            {"sku": item.sku, "quantity": item.quantity}
            for item in payload.items
        ]
    }

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{INVENTORY_URL}/inventory/reserve",
                json=inventory_payload,
            )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service is unavailable",
        ) from exc

    if response.status_code != httpx.codes.OK:
        try:
            detail = response.json().get("detail", "Inventory reservation failed")
        except ValueError:
            detail = "Inventory reservation failed"

        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
        )

    order = Order(
        customer_email=str(payload.customer_email),
        status="confirmed",
        items=[item.model_dump() for item in payload.items],
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    return order


@app.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(order_id: int, db: Session = Depends(get_db)) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
SQLAlchemy==2.0.36
psycopg[binary]==3.2.3
pydantic==2.10.4
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
```

=== FILE: inventory-api/app/database.py ===
```python
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://app:app@localhost:5432/app",
)

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
```

=== FILE: inventory-api/app/models.py ===
```python
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
```

=== FILE: inventory-api/app/schemas.py ===
```python
from pydantic import BaseModel, Field


class InventoryItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=1000)


class ReservationRequest(BaseModel):
    items: list[InventoryItem] = Field(min_length=1)


class ProductCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    quantity: int = Field(ge=0)


class ProductResponse(ProductCreate):
    id: int

    model_config = {"from_attributes": True}
```

=== FILE: inventory-api/app/main.py ===
```python
from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import Product
from .schemas import (
    ProductCreate,
    ProductResponse,
    ReservationRequest,
)


app = FastAPI(title="Inventory API", version="1.0.0")


@app.on_event("startup")
def create_tables_and_seed() -> None:
    Base.metadata.create_all(bind=engine)

    db = next(get_db())
    try:
        existing = db.scalar(select(Product).where(Product.sku == "WIDGET-001"))
        if existing is None:
            db.add_all(
                [
                    Product(
                        sku="WIDGET-001",
                        name="Example Widget",
                        quantity=100,
                    ),
                    Product(
                        sku="GADGET-001",
                        name="Example Gadget",
                        quantity=50,
                    ),
                ]
            )
            db.commit()
    finally:
        db.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/inventory/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
) -> Product:
    existing = db.scalar(select(Product).where(Product.sku == payload.sku))
    if existing is not None:
        raise HTTPException(status_code=409, detail="SKU already exists")

    product = Product(**payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


@app.get("/inventory/products", response_model=list[ProductResponse])
def list_products(db: Session = Depends(get_db)) -> list[Product]:
    return list(db.scalars(select(Product).order_by(Product.id)))


@app.post("/inventory/reserve")
def reserve_inventory(
    payload: ReservationRequest,
    db: Session = Depends(get_db),
) -> dict:
    requested: dict[str, int] = {}

    for item in payload.items:
        requested[item.sku] = requested.get(item.sku, 0) + item.quantity

    products: dict[str, Product] = {}

    for sku in requested:
        product = db.scalar(
            select(Product)
            .where(Product.sku == sku)
            .with_for_update()
        )
        if product is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Unknown SKU: {sku}",
            )

        if product.quantity < requested[sku]:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Insufficient inventory for SKU: {sku}",
            )

        products[sku] = product

    for sku, quantity in requested.items():
        products[sku].quantity -= quantity

    db.commit()

    return {
        "reserved": [
            {"sku": sku, "quantity": quantity}
            for sku, quantity in requested.items()
        ]
    }
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: shop-config
  namespace: shop
data:
  DATABASE_URL: postgresql+psycopg://app:app@postgres:5432/app
  INVENTORY_URL: http://inventory-api:8001
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-data
  namespace: shop
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 2Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: shop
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
          image: postgres:16-alpine
          ports:
            - containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: app
            - name: POSTGRES_USER
              value: app
            - name: POSTGRES_PASSWORD
              value: app
          readinessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U app -d app
            initialDelaySeconds: 5
            periodSeconds: 5
          volumeMounts:
            - name: postgres-storage
              mountPath: /var/lib/postgresql/data
      volumes:
        - name: postgres-storage
          persistentVolumeClaim:
            claimName: postgres-data
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
spec:
  selector:
    app: postgres
  ports:
    - port: 5432
      targetPort: 5432
```

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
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
      containers:
        - name: inventory-api
          image: inventory-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8001
          env:
            - name: DATABASE_URL
              valueFrom:
                configMapKeyRef:
                  name: shop-config
                  key: DATABASE_URL
          readinessProbe:
            httpGet:
              path: /health
              port: 8001
            initialDelaySeconds: 5
            periodSeconds: 5
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
spec:
  selector:
    app: inventory-api
  ports:
    - port: 8001
      targetPort: 8001
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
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
      containers:
        - name: orders-api
          image: orders-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                configMapKeyRef:
                  name: shop-config
                  key: DATABASE_URL
            - name: INVENTORY_URL
              valueFrom:
                configMapKeyRef:
                  name: shop-config
                  key: INVENTORY_URL
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
spec:
  type: ClusterIP
  selector:
    app: orders-api
  ports:
    - port: 8000
      targetPort: 8000
```

=== FILE: docker-compose.yml ===
```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: app
      POSTGRES_USER: app
      POSTGRES_PASSWORD: app
    ports:
      - "5432:5432"
    volumes:
      - postgres-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U app -d app"]
      interval: 5s
      timeout: 5s
      retries: 10

  inventory-api:
    build: ./inventory-api
    environment:
      DATABASE_URL: postgresql+psycopg://app:app@postgres:5432/app
    ports:
      - "8001:8001"
    depends_on:
      postgres:
        condition: service_healthy

  orders-api:
    build: ./orders-api
    environment:
      DATABASE_URL: postgresql+psycopg://app:app@postgres:5432/app
      INVENTORY_URL: http://inventory-api:8001
    ports:
      - "8000:8000"
    depends_on:
      postgres:
        condition: service_healthy
      inventory-api:
        condition: service_started

volumes:
  postgres-data:
```

=== FILE: README.md ===
```markdown
# Orders and Inventory Microservices

This project contains two FastAPI services backed by PostgreSQL:

- `orders-api`: creates and retrieves orders
- `inventory-api`: manages products and reserves inventory

When an order is created, `orders-api` calls `inventory-api` over HTTP before persisting the order.

## Run with Docker Compose

```bash
docker compose up --build
```

The APIs will be available at:

- Orders API: http://localhost:8000
- Inventory API: http://localhost:8001
- Orders OpenAPI UI: http://localhost:8000/docs
- Inventory OpenAPI UI: http://localhost:8001/docs

Example order:

```bash
curl -X POST http://localhost:8000/orders \
  -H 'Content-Type: application/json' \
  -d '{
    "customer_email": "customer@example.com",
    "items": [
      {"sku": "WIDGET-001", "quantity": 2}
    ]
  }'
```

The inventory service seeds these products on startup:

- `WIDGET-001` with quantity `100`
- `GADGET-001` with quantity `50`

## Build Kubernetes Images

For a local Kubernetes cluster such as Minikube:

```bash
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

With Minikube, use its Docker daemon before building:

```bash
eval "$(minikube docker-env)"
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

## Deploy to Kubernetes

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/inventory-api.yaml
kubectl apply -f k8s/orders-api.yaml
```

Check resources:

```bash
kubectl -n shop get pods
kubectl -n shop get services
```

Port-forward the orders API:

```bash
kubectl -n shop port-forward service/orders-api 8000:8000
```

Then use:

```bash
curl http://localhost:8000/health
```

This example uses startup table creation for simplicity. Production deployments should use versioned database migrations, externalized secrets, TLS, authentication, retries, and an outbox or saga pattern for stronger distributed transaction guarantees.
```