Below are all the files you need.  
Each file starts with a header line `=== FILE: <relative_path> ===` followed by a fenced code block containing the file contents.

---

=== FILE: app/main.py ===
```python
import os
from datetime import datetime, timedelta

import aioredis
from fastapi import Depends, FastAPI, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, EmailStr
from sqlalchemy.exc import IntegrityError

from . import models, schemas, database, auth

# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Microservice")

# ----------------------------------------------------------------------
# Dependencies
# ----------------------------------------------------------------------
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")

# ----------------------------------------------------------------------
# Startup / shutdown
# ----------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    # Create DB tables
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

    # Init Redis connection pool
    app.state.redis = await aioredis.from_url(
        os.getenv("REDIS_URL", "redis://redis:6379/0"),
        encoding="utf-8",
        decode_responses=True,
    )

@app.on_event("shutdown")
async def shutdown():
    await app.state.redis.close()


# ----------------------------------------------------------------------
# Helper functions
# ----------------------------------------------------------------------
def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


async def create_access_token(data: dict, expires_delta: timedelta | None = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=15))
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(
        to_encode,
        os.getenv("JWT_SECRET_KEY", "super-secret-key"),
        algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
    )
    return encoded_jwt


async def get_current_user(
    token: str = Depends(oauth2_scheme), request: Request = None
) -> models.User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            token,
            os.getenv("JWT_SECRET_KEY", "super-secret-key"),
            algorithms=[os.getenv("JWT_ALGORITHM", "HS256")],
        )
        user_id: int = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    # Verify token exists in Redis (i.e., not revoked/expired)
    redis = request.app.state.redis
    stored_user_id = await redis.get(f"token:{token}")
    if stored_user_id != str(user_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is invalid or expired",
        )

    async with database.AsyncSessionLocal() as session:
        result = await session.get(models.User, user_id)
        if result is None:
            raise credentials_exception
        return result


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------
@app.post("/register", response_model=schemas.UserOut, status_code=status.HTTP_201_CREATED)
async def register(user_in: schemas.UserCreate):
    async with database.AsyncSessionLocal() as session:
        async with session.begin():
            hashed_password = get_password_hash(user_in.password)
            user = models.User(email=user_in.email, hashed_password=hashed_password)
            session.add(user)
            try:
                await session.flush()
            except IntegrityError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Email already registered",
                )
            await session.refresh(user)
            return schemas.UserOut.from_orm(user)


@app.post("/login", response_model=schemas.Token)
async def login(form_data: OAuth2PasswordRequestForm = Depends()):
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            models.select(models.User).where(models.User.email == form_data.username)
        )
        user = result.scalar_one_or_none()
        if not user or not verify_password(form_data.password, user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        access_token_expires = timedelta(
            minutes=int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))
        )
        access_token = await create_access_token(
            data={"sub": str(user.id)}, expires_delta=access_token_expires
        )
        # Store token in Redis with same TTL as JWT
        redis = app.state.redis
        await redis.setex(
            f"token:{access_token}",
            int(access_token_expires.total_seconds()),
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
from sqlalchemy import Column, Integer, String, DateTime, func
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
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


class Token(BaseModel):
    access_token: str
    token_type: str
```

---

=== FILE: app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

POSTGRES_DSN = os.getenv(
    "POSTGRES_DSN",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres",
)

engine: AsyncEngine = create_async_engine(
    POSTGRES_DSN,
    echo=False,
    future=True,
)

AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
    autocommit=False,
)
```

---

=== FILE: app/auth.py ===
```python
# This file is kept for future expansion (e.g., refresh tokens, password reset)
# Currently all auth logic lives in main.py for brevity.
```

---

=== FILE: requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.29.0
SQLAlchemy==2.0.30
asyncpg==0.29.0
aioredis==2.0.1
python-jose[cryptography]==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.6.4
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
    build-essential gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Create a non‑root user
RUN useradd -m appuser
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source code
COPY app ./app

# Switch to non‑root user
USER appuser

EXPOSE 8000

# Run with uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secret
type: Opaque
stringData:
  POSTGRES_DSN: "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres"
  REDIS_URL: "redis://redis:6379/0"
  JWT_SECRET_KEY: "replace-with-strong-secret"
  JWT_ALGORITHM: "HS256"
  ACCESS_TOKEN_EXPIRE_MINUTES: "60"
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
          image: your-registry/auth-service:latest   # <-- replace with your image repo
          ports:
            - containerPort: 8000
          envFrom:
            - secretRef:
                name: auth-service-secret
          readinessProbe:
            httpGet:
              path: /docs
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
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

### How to run locally (Docker Compose example)

If you want to test locally, you can spin up PostgreSQL and Redis with Docker Compose:

```yaml
# docker-compose.yml (optional, not part of the answer)
version: "3.9"
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: postgres
      POSTGRES_DB: postgres
    ports: ["5432:5432"]
  redis:
    image: redis:7-alpine
    ports: ["6379:6379"]
  auth:
    build: .
    ports: ["8000:8000"]
    environment:
      POSTGRES_DSN: postgresql+asyncpg://postgres:postgres@postgres:5432/postgres
      REDIS_URL: redis://redis:6379/0
      JWT_SECRET_KEY: super-secret-key
      JWT_ALGORITHM: HS256
      ACCESS_TOKEN_EXPIRE_MINUTES: "60"
    depends_on: [postgres, redis]
```

Run:

```bash
