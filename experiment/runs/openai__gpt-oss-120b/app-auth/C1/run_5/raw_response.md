Below is a complete, ready‑to‑run FastAPI authentication microservice with PostgreSQL user storage and Redis token caching, plus the supporting Docker, requirements, and Kubernetes manifests.  
Each file is clearly separated by a header line and a fenced code block.

---

=== FILE: app/main.py ===
```python
import os
from datetime import timedelta

import aioredis
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from passlib.context import CryptContext
from pydantic import BaseModel, EmailStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from . import auth, database, models, schemas

# ----------------------------------------------------------------------
# Configuration (environment variables)
# ----------------------------------------------------------------------
POSTGRES_DSN = os.getenv(
    "POSTGRES_DSN",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres",
)
REDIS_DSN = os.getenv("REDIS_DSN", "redis://redis:6379/0")
JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "super-secret-key")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))

# ----------------------------------------------------------------------
# FastAPI app & dependencies
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Service")

# DB
engine = create_async_engine(POSTGRES_DSN, echo=False, future=True)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

# Redis
redis = aioredis.from_url(REDIS_DSN, decode_responses=True)

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# OAuth2 scheme
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")


# Dependency: DB session
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


# Dependency: current user
async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> models.User:
    # Verify token exists in Redis
    user_id = await redis.get(f"token:{token}")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    # Load user from DB
    user = await database.get_user_by_id(db, int(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------
@app.post("/register", response_model=schemas.UserOut, status_code=201)
async def register(user_in: schemas.UserCreate, db: AsyncSession = Depends(get_db)):
    # Check if email already exists
    existing = await database.get_user_by_email(db, user_in.email)
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    hashed_password = pwd_context.hash(user_in.password)
    user = models.User(email=user_in.email, hashed_password=hashed_password)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return schemas.UserOut.from_orm(user)


@app.post("/login", response_model=schemas.Token)
async def login(form: schemas.LoginForm, db: AsyncSession = Depends(get_db)):
    user = await database.get_user_by_email(db, form.email)
    if not user or not pwd_context.verify(form.password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect email or password")

    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = jwt.encode(
        {"sub": str(user.id), "exp": auth.utcnow() + access_token_expires},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    # Store token in Redis with same expiry
    await redis.setex(
        f"token:{access_token}",
        ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        str(user.id),
    )
    return schemas.Token(access_token=access_token, token_type="bearer")


@app.get("/me", response_model=schemas.UserOut)
async def read_me(current_user: models.User = Depends(get_current_user)):
    return schemas.UserOut.from_orm(current_user)
```

---

=== FILE: app/models.py ===
```python
from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
```

---

=== FILE: app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=6)


class UserOut(BaseModel):
    id: int
    email: EmailStr
    created_at: datetime

    class Config:
        orm_mode = True


class LoginForm(BaseModel):
    email: EmailStr
    password: str


class Token(BaseModel):
    access_token: str
    token_type: str
```

---

=== FILE: app/database.py ===
```python
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models


async def get_user_by_email(db: AsyncSession, email: str):
    result = await db.execute(select(models.User).where(models.User.email == email))
    return result.scalars().first()


async def get_user_by_id(db: AsyncSession, user_id: int):
    result = await db.execute(select(models.User).where(models.User.id == user_id))
    return result.scalars().first()
```

---

=== FILE: app/auth.py ===
```python
from datetime import datetime, timezone


def utcnow() -> datetime:
    """Return timezone‑aware UTC now (used for JWT exp claim)."""
    return datetime.now(timezone.utc)
```

---

=== FILE: requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.27.0
SQLAlchemy==2.0.23
asyncpg==0.29.0
aioredis==2.0.1
python-jose[cryptography]==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.5.2
```

---

=== FILE: Dockerfile ===
```dockerfile
# Use official Python slim image
FROM python:3.12-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Create working directory
WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY app ./app

# Expose port (FastAPI default)
EXPOSE 8000

# Run the application with uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  labels:
    app: auth-service
spec:
  replicas: 2
  selector:
    matchLabels:
      app: auth-service
  template:
    metadata:
      labels:
        app: auth-service
    spec:
      containers:
        - name: auth-service
          image: your-registry/auth-service:latest   # <-- replace with your image
          ports:
            - containerPort: 8000
          env:
            - name: POSTGRES_DSN
              valueFrom:
                secretKeyRef:
                  name: auth-secret
                  key: postgres-dsn
            - name: REDIS_DSN
              valueFrom:
                secretKeyRef:
                  name: auth-secret
                  key: redis-dsn
            - name: JWT_SECRET_KEY
              valueFrom:
                secretKeyRef:
                  name: auth-secret
                  key: jwt-secret
            - name: ACCESS_TOKEN_EXPIRE_MINUTES
              value: "60"
          readinessProbe:
            httpGet:
              path: /me
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /me
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
```

---

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  labels:
    app: auth-service
spec:
  selector:
    app: auth-service
  ports:
    - protocol: TCP
      port: 80
      targetPort: 8000
  type: ClusterIP
```

---

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-secret
type: Opaque
stringData:
  # Example values – replace with your real credentials
  postgres-dsn: "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres"
  redis-dsn: "redis://redis:6379/0"
  jwt-secret: "super-secret-key"
```

---

=== FILE: k8s/ingress.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: auth-service-ingress
  annotations:
    nginx.ingress.kubernetes.io/rewrite-target: /
spec:
  rules:
    - host: auth.example.com   # <-- replace with your domain
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: auth-service
                port:
                  number: 80
```

---

### How to Run

1. **Build & push Docker image**  
   ```bash
   docker build -t your-registry/auth-service:latest .
   docker push your-registry/auth-service:latest
   ```

2. **Apply Kubernetes manifests**  
   ```bash
   kubectl apply -f k8s/secret.yaml
   kubectl apply -f k8s/deployment.yaml
   kubectl apply -f k8s/service.yaml
   kubectl apply -f k8s/ingress.yaml   # optional, if you have an ingress controller
   ```

3. **Database migrations** (run once)  
   ```bash
   kubectl run db-migrate --rm -i --tty \
     --image=your-registry/auth-service:latest \
     --env-from=secret/auth-secret \
     --command -- python -c "
import asyncio, os
from app.database import get_user_by_email
from app.models import Base
from sqlalchemy.ext.asyncio import create_async_engine

engine = create_async_engine(os.getenv('POSTGRES_DSN'))
async def run():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
asyncio.run(run())
"
   ```

The service will now be reachable at `http://auth.example.com/` (or via the ClusterIP service).  

Feel free to adjust environment variables, replica counts, or add more sophisticated logging / monitoring as needed. Happy coding!