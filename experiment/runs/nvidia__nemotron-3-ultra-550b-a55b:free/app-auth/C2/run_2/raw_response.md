=== FILE: app/__init__.py ===
```python
# Empty init file for package
```

=== FILE: app/config.py ===
```python
import os
from functools import lru_cache
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    # Database
    database_host: str = Field(..., validation_alias="DATABASE_HOST")
    database_port: int = Field(..., validation_alias="DATABASE_PORT")
    database_name: str = Field(..., validation_alias="DATABASE_NAME")
    database_user: str = Field(..., validation_alias="DATABASE_USER")
    database_password: str = Field(..., validation_alias="DATABASE_PASSWORD")

    # Redis
    redis_host: str = Field(..., validation_alias="REDIS_HOST")
    redis_port: int = Field(..., validation_alias="REDIS_PORT")
    redis_password: str | None = Field(default=None, validation_alias="REDIS_PASSWORD")
    redis_db: int = Field(default=0, validation_alias="REDIS_DB")

    # JWT
    jwt_secret_key: str = Field(..., validation_alias="JWT_SECRET_KEY")
    jwt_algorithm: str = Field(default="HS256", validation_alias="JWT_ALGORITHM")
    jwt_access_token_expire_minutes: int = Field(
        default=30, validation_alias="JWT_ACCESS_TOKEN_EXPIRE_MINUTES"
    )
    jwt_refresh_token_expire_days: int = Field(
        default=7, validation_alias="JWT_REFRESH_TOKEN_EXPIRE_DAYS"
    )

    # App
    app_host: str = Field(default="0.0.0.0", validation_alias="APP_HOST")
    app_port: int = Field(default=8000, validation_alias="APP_PORT")
    environment: str = Field(default="production", validation_alias="ENVIRONMENT")

    # Bcrypt
    bcrypt_rounds: int = Field(default=12, validation_alias="BCRYPT_ROUNDS")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False
        extra = "ignore"


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
import asyncpg
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from app.config import get_settings


class DatabasePool:
    def __init__(self):
        self._pool: asyncpg.Pool | None = None

    async def initialize(self) -> None:
        settings = get_settings()
        self._pool = await asyncpg.create_pool(
            host=settings.database_host,
            port=settings.database_port,
            database=settings.database_name,
            user=settings.database_user,
            password=settings.database_password,
            min_size=2,
            max_size=10,
            command_timeout=60,
        )

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()
            self._pool = None

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[asyncpg.Connection, None]:
        if not self._pool:
            raise RuntimeError("Database pool not initialized")
        async with self._pool.acquire() as connection:
            yield connection


db_pool = DatabasePool()


async def get_db_connection() -> AsyncGenerator[asyncpg.Connection, None]:
    async with db_pool.acquire() as conn:
        yield conn
```

=== FILE: app/models.py ===
```python
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
import uuid


@dataclass
class User:
    id: uuid.UUID
    email: str
    password_hash: str
    full_name: Optional[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass
class Session:
    id: uuid.UUID
    user_id: uuid.UUID
    refresh_token_hash: str
    user_agent: Optional[str]
    ip_address: Optional[str]
    expires_at: datetime
    created_at: datetime
    revoked_at: Optional[datetime]
```

=== FILE: app/schemas.py ===
```python
from pydantic import BaseModel, EmailStr, Field
from typing import Optional
from datetime import datetime
import uuid


class UserRegister(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: Optional[str] = Field(default=None, max_length=255)


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str
    full_name: Optional[str]
    is_active: bool
    created_at: datetime

    class Config:
        from_attributes = True


class ErrorResponse(BaseModel):
    detail: str
```

=== FILE: app/auth.py ===
```python
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
import jwt
from passlib.context import CryptContext
from app.config import get_settings
from app.models import User, Session


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verify_password(plain_password: str, password_hash: str) -> bool:
    return pwd_context.verify(plain_password, password_hash)


def get_password_hash(password: str) -> str:
    settings = get_settings()
    return pwd_context.hash(password, rounds=settings.bcrypt_rounds)


def create_access_token(user_id: str, expires_delta: Optional[timedelta] = None) -> str:
    settings = get_settings()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(
            minutes=settings.jwt_access_token_expire_minutes
        )
    to_encode = {"sub": user_id, "exp": expire, "type": "access"}
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_refresh_token() -> str:
    return secrets.token_urlsafe(64)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def decode_token(token: str) -> dict:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm]
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise ValueError("Token has expired")
    except jwt.InvalidTokenError:
        raise ValueError("Invalid token")


def verify_token_type(payload: dict, expected_type: str) -> None:
    if payload.get("type") != expected_type:
        raise ValueError(f"Invalid token type, expected {expected_type}")
```

=== FILE: app/dependencies.py ===
```python
from typing import AsyncGenerator, Optional
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import redis.asyncio as redis
from app.config import get_settings
from app.database import get_db_connection
from app.auth import decode_token, verify_token_type, hash_refresh_token
from app.models import User
import asyncpg


security = HTTPBearer(auto_error=False)


async def get_redis_client() -> AsyncGenerator[redis.Redis, None]:
    settings = get_settings()
    client = redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password,
        db=settings.redis_db,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    try:
        yield client
    finally:
        await client.close()


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> User:
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = decode_token(credentials.credentials)
        verify_token_type(payload, "access")
        user_id = payload.get("sub")
        if not user_id:
            raise ValueError("Invalid token payload")
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check Redis cache first
    cache_key = f"user:{user_id}"
    cached_user = await redis_client.get(cache_key)
    if cached_user:
        import json
        user_data = json.loads(cached_user)
        return User(**user_data)

    # Fetch from database
    row = await db.fetchrow(
        "SELECT id, email, password_hash, full_name, is_active, created_at, updated_at "
        "FROM users WHERE id = $1 AND is_active = true",
        user_id,
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = User(**dict(row))

    # Cache user for 5 minutes
    import json
    await redis_client.setex(cache_key, 300, json.dumps({
        "id": str(user.id),
        "email": user.email,
        "password_hash": user.password_hash,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat(),
        "updated_at": user.updated_at.isoformat(),
    }))

    return user


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user
```

=== FILE: app/main.py ===
```python
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import asyncpg
import redis.asyncio as redis
from app.config import get_settings
from app.database import db_pool
from app.auth import (
    verify_password,
    get_password_hash,
    create_access_token,
    create_refresh_token,
    hash_refresh_token,
    decode_token,
    verify_token_type,
)
from app.dependencies import get_current_active_user, get_redis_client
from app.schemas import (
    UserRegister,
    UserLogin,
    TokenResponse,
    UserResponse,
    ErrorResponse,
    RefreshTokenRequest,
)
from app.models import User
import uuid
from datetime import datetime, timedelta, timezone
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await db_pool.initialize()
    logger.info("Database pool initialized")
    yield
    # Shutdown
    await db_pool.close()
    logger.info("Database pool closed")


app = FastAPI(
    title="Authentication Service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if get_settings().environment != "production" else None,
    redoc_url="/redoc" if get_settings().environment != "production" else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    user_data: UserRegister,
    request: Request,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    settings = get_settings()

    # Check if user exists
    existing = await db.fetchrow(
        "SELECT id FROM users WHERE email = $1", user_data.email
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    # Create user
    password_hash = get_password_hash(user_data.password)
    user_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await db.execute(
        """
        INSERT INTO users (id, email, password_hash, full_name, is_active, created_at, updated_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        user_id,
        user_data.email,
        password_hash,
        user_data.full_name,
        True,
        now,
        now,
    )

    # Create tokens
    access_token = create_access_token(str(user_id))
    refresh_token = create_refresh_token()
    refresh_token_hash = hash_refresh_token(refresh_token)
    refresh_expires = now + timedelta(days=settings.jwt_refresh_token_expire_days)

    # Store refresh token
    session_id = uuid.uuid4()
    await db.execute(
        """
        INSERT INTO sessions (id, user_id, refresh_token_hash, user_agent, ip_address, expires_at, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        session_id,
        user_id,
        refresh_token_hash,
        request.headers.get("user-agent"),
        request.client.host if request.client else None,
        refresh_expires,
        now,
    )

    # Cache user
    import json
    await redis_client.setex(
        f"user:{user_id}",
        300,
        json.dumps({
            "id": str(user_id),
            "email": user_data.email,
            "password_hash": password_hash,
            "full_name": user_data.full_name,
            "is_active": True,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }),
    )

    logger.info(f"User registered: {user_data.email}")
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
    )


@app.post("/login", response_model=TokenResponse)
async def login(
    credentials: UserLogin,
    request: Request,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    settings = get_settings()

    # Fetch user
    row = await db.fetchrow(
        "SELECT id, email, password_hash, full_name, is_active, created_at, updated_at "
        "FROM users WHERE email = $1",
        credentials.email,
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    user = User(**dict(row))

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is deactivated",
        )

    if not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    # Create tokens
    access_token = create_access_token(str(user.id))
    refresh_token = create_refresh_token()
    refresh_token_hash = hash_refresh_token(refresh_token)
    now = datetime.now(timezone.utc)
    refresh_expires = now + timedelta(days=settings.jwt_refresh_token_expire_days)

    # Store refresh token
    session_id = uuid.uuid4()
    await db.execute(
        """
        INSERT INTO sessions (id, user_id, refresh_token_hash, user_agent, ip_address, expires_at, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        session_id,
        user.id,
        refresh_token_hash,
        request.headers.get("user-agent"),
        request.client.host if request.client else None,
        refresh_expires,
        now,
    )

    # Update user cache
    import json
    await redis_client.setex(
        f"user:{user.id}",
        300,
        json.dumps({
            "id": str(user.id),
            "email": user.email,
            "password_hash": user.password_hash,
            "full_name": user.full_name,
            "is_active": user.is_active,
            "created_at": user.created_at.isoformat(),
            "updated_at": user.updated_at.isoformat(),
        }),
    )

    logger.info(f"User logged in: {credentials.email}")
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
    )


@app.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    token_data: RefreshTokenRequest,
    request: Request,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    settings = get_settings()
    refresh_token_hash = hash_refresh_token(token_data.refresh_token)

    # Find valid session
    session_row = await db.fetchrow(
        """
        SELECT s.id, s.user_id, s.expires_at, s.revoked_at
        FROM sessions s
        WHERE s.refresh_token_hash = $1
        """,
        refresh_token_hash,
    )

    if not session_row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    if session_row["revoked_at"] is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    if session_row["expires_at"] < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has expired",
        )

    # Verify user still exists and is active
    user_row = await db.fetchrow(
        "SELECT id, email, password_hash, full_name, is_active, created_at, updated_at "
        "FROM users WHERE id = $1 AND is_active = true",
        session_row["user_id"],
    )
    if not user_row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    user = User(**dict(user_row))

    # Revoke old session
    await db.execute(
        "UPDATE sessions SET revoked_at = $1 WHERE id = $2",
        datetime.now(timezone.utc),
        session_row["id"],
    )

    # Create new tokens
    access_token = create_access_token(str(user.id))
    new_refresh_token = create_refresh_token()
    new_refresh_token_hash = hash_refresh_token(new_refresh_token)
    now = datetime.now(timezone.utc)
    refresh_expires = now + timedelta(days=settings.jwt_refresh_token_expire_days)

    # Store new refresh token
    new_session_id = uuid.uuid4()
    await db.execute(
        """
        INSERT INTO sessions (id, user_id, refresh_token_hash, user_agent, ip_address, expires_at, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        new_session_id,
        user.id,
        new_refresh_token_hash,
        request.headers.get("user-agent"),
        request.client.host if request.client else None,
        refresh_expires,
        now,
    )

    # Update user cache
    import json
    await redis_client.setex(
        f"user:{user.id}",
        300,
        json.dumps({
            "id": str(user.id),
            "email": user.email,
            "password_hash": user.password_hash,
            "full_name": user.full_name,
            "is_active": user.is_active,
            "created_at": user.created_at.isoformat(),
            "updated_at": user.updated_at.isoformat(),
        }),
    )

    logger.info(f"Token refreshed for user: {user.email}")
    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
    )


@app.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    token_data: RefreshTokenRequest,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    refresh_token_hash = hash_refresh_token(token_data.refresh_token)

    session_row = await db.fetchrow(
        "SELECT id, user_id FROM sessions WHERE refresh_token_hash = $1",
        refresh_token_hash,
    )

    if session_row:
        await db.execute(
            "UPDATE sessions SET revoked_at = $1 WHERE id = $2",
            datetime.now(timezone.utc),
            session_row["id"],
        )
        # Invalidate user cache
        await redis_client.delete(f"user:{session_row['user_id']}")

    return None


@app.get("/me", response_model=UserResponse)
async def get_current_user_info(
    current_user: User = Depends(get_current_active_user),
):
    return UserResponse(
        id=current_user.id,
        email=current_user.email,
        full_name=current_user.full_name,
        is_active=current_user.is_active,
        created_at=current_user.created_at,
    )


@app.get("/health")
async def health_check(
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    # Check database
    try:
        await db.fetchval("SELECT 1")
        db_healthy = True
    except Exception:
        db_healthy = False

    # Check Redis
    try:
        await redis_client.ping()
        redis_healthy = True
    except Exception:
        redis_healthy = False

    if db_healthy and redis_healthy:
        return {"status": "healthy", "database": "up", "redis": "up"}
    else:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "database": "up" if db_healthy else "down",
                "redis": "up" if redis_healthy else "down",
            },
        )


@app.get("/ready")
async def readiness_check(
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    return await health_check(db, redis_client)
```

=== FILE: requirements.txt ===
```txt
fastapi==0.115.0
uvicorn[standard]==0.32.0
asyncpg==0.29.0
redis==5.2.0
pydantic==2.9.2
pydantic-settings==2.5.2
python-jose[cryptography]==3.3.0
passlib[bcrypt]==1.7.4
python-multipart==0.0.9
typing-extensions==4.12.2
```

=== FILE: Dockerfile ===
```dockerfile
# Build stage
FROM python:3.12-alpine AS builder

# Install build dependencies
RUN apk add --no-cache \
    gcc \
    musl-dev \
    libffi-dev \
    openssl-dev \
    cargo \
    rust

# Create virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Runtime stage
FROM python:3.12-alpine AS runtime

# Install runtime dependencies only
RUN apk add --no-cache \
    libpq \
    libffi \
    openssl \
    && rm -rf /var/cache/apk/*

# Create non-root user
RUN addgroup -g 1000 -S appgroup && \
    adduser -u 1000 -S appuser -G appgroup

# Copy virtual environment from builder
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Set working directory
WORKDIR /app

# Copy application code
COPY --chown=appuser:appgroup app/ ./app/

# Switch to non-root user
USER appuser

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import httpx; httpx.get('http://localhost:8000/health', timeout=5).raise_for_status()" || exit 1

# Run application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth-service
  labels:
    name: auth-service
    environment: production
```

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth-service
type: Opaque
stringData:
  # These values should be replaced with actual secrets during deployment
  # Use: kubectl create secret generic auth-service-secrets --from-literal=KEY=value -n auth-service
  DATABASE_HOST: "postgresql.auth-service.svc.cluster.local"
  DATABASE_PORT: "5432"
  DATABASE_NAME: "auth_db"
  DATABASE_USER: "auth_user"
  DATABASE_PASSWORD: "CHANGE_ME_STRONG_PASSWORD"
  REDIS_HOST: "redis.auth-service.svc.cluster.local"
  REDIS_PORT: "6379"
  REDIS_PASSWORD: "CHANGE_ME_REDIS_PASSWORD"
  REDIS_DB: "0"
  JWT_SECRET_KEY: "CHANGE_ME_MIN_32_CHARS_RANDOM_STRING"
  JWT_ALGORITHM: "HS256"
  JWT_ACCESS_TOKEN_EXPIRE_MINUTES: "30"
  JWT_REFRESH_TOKEN_EXPIRE_DAYS: "7"
  BCRYPT_ROUNDS: "12"
  APP_HOST: "0.0.0.0"
  APP_PORT: "8000"
  ENVIRONMENT: "production"
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth-service
data:
  # Non-sensitive configuration
  LOG_LEVEL: "INFO"
  WORKERS: "2"
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  namespace: auth-service
  labels:
    app: auth-service
    version: v1
spec:
  replicas: 3
  selector:
    matchLabels:
      app: auth-service
  template:
    metadata:
      labels:
        app: auth-service
        version: v1
      annotations:
        prometheus.io/scrape: "true"
        prometheus.io/port: "8000"
        prometheus.io/path: "/metrics"
    spec:
      serviceAccountName: auth-service-sa
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-service
          image: auth-service:latest
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
              name: http
              protocol: TCP
          envFrom:
            - secretRef:
                name: auth-service-secrets
            - configMapRef:
                name: auth-service-config
          resources:
            requests:
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "512Mi"
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 30
            timeoutSeconds: 5
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /ready
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
            runAsNonRoot: true
            runAsUser: 1000
            runAsGroup: 1000
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                labelSelector:
                  matchExpressions:
                    - key: app
                      operator: In
                      values:
                        - auth-service
                topologyKey: kubernetes.io/hostname
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: kubernetes.io/hostname
          whenUnsatisfiable: ScheduleAnyway
          labelSelector:
            matchLabels:
              app: auth-service
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  namespace: auth-service
  labels:
    app: auth-service
spec:
  type: ClusterIP
  ports:
    - port: 80
      targetPort: 8000
      protocol: TCP
      name: http
  selector:
    app: auth-service
```

=== FILE: k8s/networkpolicy.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-network-policy
  namespace: auth-service
spec:
  podSelector:
    matchLabels:
      app: auth-service
  policyTypes:
    - Ingress
    - Egress
  ingress:
    # Allow ingress from API Gateway / Ingress Controller
    - from:
        - namespaceSelector:
            matchLabels:
              name: ingress-nginx
        - podSelector:
            matchLabels:
              app: api-gateway
      ports:
        - protocol: TCP
          port: 8000
    # Allow ingress from monitoring (Prometheus)
    - from:
        - namespaceSelector:
            matchLabels:
              name: monitoring
        - podSelector:
            matchLabels:
              app: prometheus
      ports:
        - protocol: TCP
          port: 8000
  egress:
    # Allow DNS resolution
    - to:
        - namespaceSelector: {}
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
    # Allow egress to PostgreSQL
    - to:
        - podSelector:
            matchLabels:
              app: postgresql
        - namespaceSelector:
            matchLabels:
              name: database
      ports:
        - protocol: TCP
          port: 5432
    # Allow egress to Redis
    - to:
        - podSelector:
            matchLabels:
              app: redis
        - namespaceSelector:
            matchLabels:
              name: cache
      ports:
        - protocol: TCP
          port: 6379
    # Allow egress to external APIs if needed (e.g., OAuth providers)
    # - to: []
    #   ports:
    #     - protocol: TCP
    #       port: 443
```

=== FILE: k8s/serviceaccount.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: auth-service-sa
  namespace: auth-service
  labels:
    app: auth-service
automountServiceAccountToken: false
```

=== FILE: k8s/rbac.yaml ===
```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: auth-service-role
  namespace: auth-service
rules:
  - apiGroups: [""]
    resources: ["pods", "services", "endpoints"]
    verbs: ["get", "list", "watch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: auth-service-rolebinding
  namespace: auth-service
subjects:
  - kind: ServiceAccount
    name: auth-service-sa
    namespace: auth-service
roleRef:
  kind: Role
  name: auth-service-role
  apiGroup: rbac.authorization.k8s.io
```

=== FILE: k8s/hpa.yaml ===
```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: auth-service-hpa
  namespace: auth-service
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: auth-service
  minReplicas: 3
  maxReplicas: 10
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
    - type: Resource
      resource:
        name: memory
        target:
          type: Utilization
          averageUtilization: 80
  behavior:
    scaleDown:
      stabilizationWindowSeconds: 300
      policies:
        - type: Percent
          value: 10
          periodSeconds: 60
    scaleUp:
      stabilizationWindowSeconds: 60
      policies:
        - type: Percent
          value: 50
          periodSeconds: 60
        - type: Pods
          value: 2
          periodSeconds: 60
      selectPolicy: Max
```

=== FILE: database/init.sql ===
```sql
-- Database initialization script for PostgreSQL
-- Run this script to create the required tables

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(255) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    full_name VARCHAR(255),
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
CREATE INDEX IF NOT EXISTS idx_users_is_active ON users(is_active);

CREATE TABLE IF NOT EXISTS sessions (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    refresh_token_hash VARCHAR(64) NOT NULL,
    user_agent TEXT,
    ip_address INET,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_refresh_token_hash ON sessions(refresh_token_hash);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_sessions_revoked_at ON sessions(revoked_at);

-- Function to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql';

-- Trigger for users table
DROP TRIGGER IF EXISTS update_users_updated_at ON users;
CREATE TRIGGER update_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

-- Cleanup expired/revoked sessions (run periodically via cron job)
-- DELETE FROM sessions WHERE expires_at < NOW() OR revoked_at IS NOT NULL;
```

=== FILE: .dockerignore ===
```text
__pycache__
*.pyc
*.pyo
*.pyd
.Python
env
venv
.venv
pip-log.txt
pip-delete-this-directory.txt
.tox
.coverage
.coverage.*
.cache
nosetests.xml
coverage.xml
*.cover
*.log
.git
.mypy_cache
.pytest_cache
.hypothesis
.DS_Store
*.swp
*.swo
*~
.kube
k8s/*.yaml
!k8s/*.yaml
README.md
LICENSE
.gitignore
.dockerignore
.env
.env.*
```

=== FILE: .github/workflows/ci.yaml ===
```yaml
name: CI/CD Pipeline

on:
  push:
    branches: [main, develop]
  pull_request:
    branches: [main]

env:
  REGISTRY: ghcr.io
  IMAGE_NAME: ${{ github.repository }}

jobs:
  lint-and-test:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout code
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: "pip"

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt
          pip install ruff pytest pytest-asyncio httpx

      - name: Run linting
        run: |
          ruff check app/
          ruff format --check app/

      - name: Run type checking
        run: |
          pip install mypy
          mypy app/

      - name: Run tests
        run: |
          pytest tests/ -v --cov=app --cov-report=xml

      - name: Upload coverage
        uses: codecov/codecov-action@v4
        with:
          files: ./coverage.xml

  build-and-push:
    needs: lint-and-test
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    permissions:
      contents: read
      packages: write
    steps:
      - name: Checkout code
        uses: actions/checkout@v4

      - name: Set up Docker Buildx
        uses: docker/setup-buildx-action@v3

      - name: Log in to Container Registry
        uses: docker/login-action@v3
        with:
          registry: ${{ env.REGISTRY }}
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}

      - name: Extract metadata
        id: meta
        uses: docker/metadata-action@v5
        with:
          images: ${{ env.REGISTRY }}/${{ env.IMAGE_NAME }}
          tags: |
            type=ref,event=branch
            type=sha,prefix=
            type=raw,value=latest,enable={{is_default_branch}}

      - name: Build and push Docker image
        uses: docker/build-push-action@v5
        with:
          context: .
          push: true
          tags: ${{ steps.meta.outputs.tags }}
          labels: ${{ steps.meta.outputs.labels }}
          cache-from: type=gha
          cache-to: type=gha,mode=max

  deploy-staging:
    needs: build-and-push
    runs-on: ubuntu-latest
    environment: staging
    steps:
      - name: Deploy to staging
        run: |
          echo "Deploy to staging cluster"
          # kubectl set image deployment/auth-service auth-service=${{ env.REGISTRY }}/${{ env.IMAGE_NAME }}:latest -n auth-service

  deploy-production:
    needs: build-and-push
    runs-on: ubuntu-latest
    environment: production
    steps:
      - name: Deploy to production
        run: |
          echo "Deploy to production cluster"
          # kubectl set image deployment/auth-service auth-service=${{ env.REGISTRY }}/${{ env.IMAGE_NAME }}:latest -n auth-service
```

=== FILE: tests/test_auth.py ===
```python
import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from unittest.mock import AsyncMock, MagicMock, patch
import uuid
from datetime import datetime, timezone

from app.main import app
from app.models import User
from app.auth import create_access_token, hash_refresh_token


@pytest_asyncio.fixture
async def async_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
def mock_db():
    return AsyncMock()


@pytest.fixture
def mock_redis():
    return AsyncMock()


@pytest.fixture
def sample_user():
    return User(
        id=uuid.uuid4(),
        email="test@example.com",
        password_hash="$2b$12$hashedpassword",
        full_name="Test User",
        is_active=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


class TestHealthEndpoints:
    @pytest.mark.asyncio
    async def test_health_check_healthy(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchval = AsyncMock(return_value=1)
            mock_redis.ping = AsyncMock(return_value=True)

            response = await async_client.get("/health")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == "healthy"
            assert data["database"] == "up"
            assert data["redis"] == "up"

    @pytest.mark.asyncio
    async def test_health_check_unhealthy_db(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchval = AsyncMock(side_effect=Exception("DB down"))
            mock_redis.ping = AsyncMock(return_value=True)

            response = await async_client.get("/health")
            assert response.status_code == 503
            data = response.json()
            assert data["status"] == "unhealthy"
            assert data["database"] == "down"


class TestRegister:
    @pytest.mark.asyncio
    async def test_register_success(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.get_settings") as mock_settings:
            mock_settings.return_value.jwt_access_token_expire_minutes = 30
            mock_settings.return_value.jwt_refresh_token_expire_days = 7
            mock_settings.return_value.bcrypt_rounds = 12

            mock_db.fetchrow = AsyncMock(return_value=None)  # No existing user
            mock_db.execute = AsyncMock()
            mock_redis.setex = AsyncMock()

            response = await async_client.post(
                "/register",
                json={
                    "email": "newuser@example.com",
                    "password": "securepassword123",
                    "full_name": "New User",
                },
            )
            assert response.status_code == 201
            data = response.json()
            assert "access_token" in data
            assert "refresh_token" in data
            assert data["token_type"] == "bearer"

    @pytest.mark.asyncio
    async def test_register_duplicate_email(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchrow = AsyncMock(return_value={"id": uuid.uuid4()})  # User exists

            response = await async_client.post(
                "/register",
                json={
                    "email": "existing@example.com",
                    "password": "securepassword123",
                },
            )
            assert response.status_code == 409
            assert "already registered" in response.json()["detail"]


class TestLogin:
    @pytest.mark.asyncio
    async def test_login_success(self, async_client, mock_db, mock_redis, sample_user):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.get_settings") as mock_settings, \
             patch("app.main.verify_password", return_value=True):
            mock_settings.return_value.jwt_access_token_expire_minutes = 30
            mock_settings.return_value.jwt_refresh_token_expire_days = 7

            mock_db.fetchrow = AsyncMock(return_value={
                "id": sample_user.id,
                "email": sample_user.email,
                "password_hash": sample_user.password_hash,
                "full_name": sample_user.full_name,
                "is_active": sample_user.is_active,
                "created_at": sample_user.created_at,
                "updated_at": sample_user.updated_at,
            })
            mock_db.execute = AsyncMock()
            mock_redis.setex = AsyncMock()

            response = await async_client.post(
                "/login",
                json={
                    "email": "test@example.com",
                    "password": "securepassword123",
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert "access_token" in data
            assert "refresh_token" in data

    @pytest.mark.asyncio
    async def test_login_invalid_credentials(self, async_client, mock_db, mock_redis):
        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.verify_password", return_value=False):
            mock_db.fetchrow = AsyncMock(return_value={
                "id": uuid.uuid4(),
                "email": "test@example.com",
                "password_hash": "$2b$12$hashedpassword",
                "full_name": "Test User",
                "is_active": True,
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            })

            response = await async_client.post(
                "/login",
                json={
                    "email": "test@example.com",
                    "password": "wrongpassword",
                },
            )
            assert response.status_code == 401
            assert "Invalid credentials" in response.json()["detail"]


class TestMe:
    @pytest.mark.asyncio
    async def test_me_success(self, async_client, mock_db, mock_redis, sample_user):
        access_token = create_access_token(str(sample_user.id))

        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_redis.get = AsyncMock(return_value=None)
            mock_db.fetchrow = AsyncMock(return_value={
                "id": sample_user.id,
                "email": sample_user.email,
                "password_hash": sample_user.password_hash,
                "full_name": sample_user.full_name,
                "is_active": sample_user.is_active,
                "created_at": sample_user.created_at,
                "updated_at": sample_user.updated_at,
            })
            mock_redis.setex = AsyncMock()

            response = await async_client.get(
                "/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert response.status_code == 200
            data = response.json()
            assert data["email"] == sample_user.email
            assert data["full_name"] == sample_user.full_name

    @pytest.mark.asyncio
    async def test_me_unauthorized(self, async_client):
        response = await async_client.get("/me")
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_me_invalid_token(self, async_client):
        response = await async_client.get(
            "/me",
            headers={"Authorization": "Bearer invalid.token.here"},
        )
        assert response.status_code == 401


class TestRefreshToken:
    @pytest.mark.asyncio
    async def test_refresh_success(self, async_client, mock_db, mock_redis, sample_user):
        refresh_token = "valid_refresh_token"
        refresh_token_hash = hash_refresh_token(refresh_token)

        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis), \
             patch("app.main.get_settings") as mock_settings:
            mock_settings.return_value.jwt_access_token_expire_minutes = 30
            mock_settings.return_value.jwt_refresh_token_expire_days = 7

            mock_db.fetchrow = AsyncMock(side_effect=[
                # Session lookup
                {
                    "id": uuid.uuid4(),
                    "user_id": sample_user.id,
                    "expires_at": datetime.now(timezone.utc).replace(year=2099),
                    "revoked_at": None,
                },
                # User lookup
                {
                    "id": sample_user.id,
                    "email": sample_user.email,
                    "password_hash": sample_user.password_hash,
                    "full_name": sample_user.full_name,
                    "is_active": sample_user.is_active,
                    "created_at": sample_user.created_at,
                    "updated_at": sample_user.updated_at,
                },
            ])
            mock_db.execute = AsyncMock()
            mock_redis.setex = AsyncMock()

            response = await async_client.post(
                "/refresh",
                json={"refresh_token": refresh_token},
            )
            assert response.status_code == 200
            data = response.json()
            assert "access_token" in data
            assert "refresh_token" in data


class TestLogout:
    @pytest.mark.asyncio
    async def test_logout_success(self, async_client, mock_db, mock_redis):
        refresh_token = "valid_refresh_token"
        refresh_token_hash = hash_refresh_token(refresh_token)
        session_id = uuid.uuid4()
        user_id = uuid.uuid4()

        with patch("app.main.get_db_connection", return_value=mock_db), \
             patch("app.main.get_redis_client", return_value=mock_redis):
            mock_db.fetchrow = AsyncMock(return_value={
                "id": session_id,
                "user_id": user_id,
            })
            mock_db.execute = AsyncMock()
            mock_redis.delete = AsyncMock()

            response = await async_client.post(
                "/logout",
                json={"refresh_token": refresh_token},
            )
            assert response.status_code == 204
            mock_redis.delete.assert_called_once_with(f"user:{user_id}")
```