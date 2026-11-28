=== FILE: app/config.py ===
```python
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    log_level: str = "INFO"

    database_url: str  # postgresql+asyncpg://user:pass@host:5432/db
    redis_url: str     # redis://host:6379/0

    jwt_secret: str    # required; no insecure default
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "auth-service"
    access_token_ttl_seconds: int = 900
    user_cache_ttl_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    pool_size=10,
    max_overflow=20,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
```

=== FILE: app/models.py ===
```python
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: app/schemas.py ===
```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=72)
    full_name: str | None = Field(default=None, max_length=255)

    @field_validator("password")
    @classmethod
    def _bcrypt_byte_limit(cls, value: str) -> str:
        # bcrypt only considers the first 72 bytes; reject longer inputs explicitly.
        if len(value.encode("utf-8")) > 72:
            raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
        return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    full_name: str | None
    is_active: bool
    created_at: datetime
```

=== FILE: app/security.py ===
```python
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.config import Settings


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(user_id: uuid.UUID, session_id: str, settings: Settings) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "sid": session_id,
        "iss": settings.jwt_issuer,
        "iat": now,
        "exp": now + timedelta(seconds=settings.access_token_ttl_seconds),
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> dict:
    # Raises jwt.PyJWTError subclasses on any validation failure.
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iat", "sub", "sid", "iss"]},
    )
```

=== FILE: app/cache.py ===
```python
import uuid

from redis.asyncio import Redis

from app.schemas import UserOut


class SessionCache:
    """Redis-backed session store and user-profile cache."""

    SESSION_PREFIX = "session:"
    USER_PREFIX = "user:"

    def __init__(self, redis: Redis, user_ttl: int) -> None:
        self._redis = redis
        self._user_ttl = user_ttl

    # ----- sessions -------------------------------------------------------
    async def create_session(self, session_id: str, user_id: uuid.UUID, ttl: int) -> None:
        await self._redis.set(f"{self.SESSION_PREFIX}{session_id}", str(user_id), ex=ttl)

    async def session_exists(self, session_id: str) -> bool:
        return await self._redis.exists(f"{self.SESSION_PREFIX}{session_id}") == 1

    async def revoke_session(self, session_id: str) -> None:
        await self._redis.delete(f"{self.SESSION_PREFIX}{session_id}")

    # ----- user profile cache ---------------------------------------------
    async def get_user(self, user_id: uuid.UUID) -> UserOut | None:
        raw = await self._redis.get(f"{self.USER_PREFIX}{user_id}")
        return UserOut.model_validate_json(raw) if raw else None

    async def set_user(self, user: UserOut) -> None:
        await self._redis.set(
            f"{self.USER_PREFIX}{user.id}",
            user.model_dump_json(),
            ex=self._user_ttl,
        )

    async def invalidate_user(self, user_id: uuid.UUID) -> None:
        await self._redis.delete(f"{self.USER_PREFIX}{user_id}")
```

=== FILE: app/dependencies.py ===
```python
import uuid

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import SessionCache
from app.config import get_settings
from app.database import get_db
from app.models import User
from app.schemas import UserOut
from app.security import decode_access_token

bearer_scheme = HTTPBearer(auto_error=False)


def get_cache(request: Request) -> SessionCache:
    settings = get_settings()
    return SessionCache(request.app.state.redis, user_ttl=settings.user_cache_ttl_seconds)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
    cache: SessionCache = Depends(get_cache),
) -> UserOut:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    settings = get_settings()
    try:
        claims = decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized()

    session_id = claims["sid"]
    try:
        user_id = uuid.UUID(claims["sub"])
    except ValueError:
        raise _unauthorized()

    # The session must still exist in Redis (enables server-side revocation).
    if not await cache.session_exists(session_id):
        raise _unauthorized()

    cached = await cache.get_user(user_id)
    if cached is not None:
        return cached

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized()

    profile = UserOut.model_validate(user)
    await cache.set_user(profile)
    return profile
```

=== FILE: app/routers/auth.py ===
```python
import asyncio
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import SessionCache
from app.config import get_settings
from app.database import get_db
from app.dependencies import get_cache, get_current_user
from app.models import User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import create_access_token, hash_password, verify_password

router = APIRouter(tags=["auth"])

# Used to equalize timing when the email does not exist (prevents user enumeration).
_DUMMY_HASH = hash_password("timing-equalization-dummy")


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, db: AsyncSession = Depends(get_db)) -> UserOut:
    email = payload.email.lower()
    password_hash = await asyncio.to_thread(hash_password, payload.password)

    user = User(email=email, full_name=payload.full_name, password_hash=password_hash)
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
    cache: SessionCache = Depends(get_cache),
) -> TokenResponse:
    settings = get_settings()
    email = payload.email.lower()

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    hashed = user.password_hash if user else _DUMMY_HASH
    password_ok = await asyncio.to_thread(verify_password, payload.password, hashed)

    if user is None or not password_ok or not user.is_active:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    session_id = str(uuid4())
    await cache.create_session(session_id, user.id, ttl=settings.access_token_ttl_seconds)
    await cache.set_user(UserOut.model_validate(user))

    token = create_access_token(user.id, session_id, settings)
    return TokenResponse(access_token=token, expires_in=settings.access_token_ttl_seconds)


@router.get("/me", response_model=UserOut)
async def me(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    return current_user
```

=== FILE: app/main.py ===
```python
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from redis.asyncio import Redis
from sqlalchemy import text

from app import models  # noqa: F401  (ensure models are registered with Base)
from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.routers import auth

logging.basicConfig(level=get_settings().log_level)
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    # NOTE: create_all is convenient for bootstrapping. For production schema
    # evolution, replace with Alembic migrations run as a separate Job.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    await redis.ping()
    app.state.redis = redis
    logger.info("auth-service started")

    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


app = FastAPI(title="Auth Service", version="1.0.0", lifespan=lifespan)
app.include_router(auth.router)


@app.get("/healthz", status_code=200)
async def liveness() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
async def readiness(response: Response) -> dict:
    checks = {"postgres": "ok", "redis": "ok"}
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        checks["postgres"] = "error"
    try:
        await app.state.redis.ping()
    except Exception:  # noqa: BLE001
        checks["redis"] = "error"

    if "error" in checks.values():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if "error" not in checks.values() else "degraded", "checks": checks}
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.32.1
pydantic==2.10.3
pydantic-settings==2.6.1
email-validator==2.2.0
sqlalchemy==2.0.36
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
bcrypt==4.2.1
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Non-root user with a numeric UID so Kubernetes runAsNonRoot can verify it.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001:10001
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    app.kubernetes.io/part-of: auth-platform
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  LOG_LEVEL: "INFO"
  JWT_ALGORITHM: "HS256"
  JWT_ISSUER: "auth-service"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  USER_CACHE_TTL_SECONDS: "300"
```

=== FILE: k8s/secret.yaml ===
```yaml
# Do NOT commit real values. Populate via Sealed Secrets, External Secrets
# Operator, or `kubectl create secret generic ... --from-literal=...`.
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
type: Opaque
stringData:
  DATABASE_URL: "postgresql+asyncpg://auth:CHANGE_ME@postgres.auth.svc.cluster.local:5432/auth"
  REDIS_URL: "redis://:CHANGE_ME@redis.auth.svc.cluster.local:6379/0"
  JWT_SECRET: "CHANGE_ME_TO_A_LONG_RANDOM_VALUE_AT_LEAST_32_BYTES"
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
spec:
  replicas: 2
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth-service
      annotations:
        prometheus.io/scrape: "false"
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-service
          image: registry.example.com/auth-service:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: auth-service-config
            - secretRef:
                name: auth-service-secrets
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          env:
            - name: PYTHONDONTWRITEBYTECODE
              value: "1"
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                topologyKey: kubernetes.io/hostname
                labelSelector:
                  matchLabels:
                    app.kubernetes.io/name: auth-service
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: auth-service
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/hpa.yaml ===
```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: auth-service
  namespace: auth
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: auth-service
  minReplicas: 2
  maxReplicas: 10
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
```

=== FILE: k8s/pdb.yaml ===
```yaml
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: auth-service
  namespace: auth
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
```

---

**Notes**

- **Endpoints:** `POST /register` (201, 409 on duplicate email), `POST /login` (returns a JWT bearer token), `GET /me` (requires `Authorization: Bearer <token>`). `/healthz` and `/readyz` are for Kubernetes probes.
- **Session model:** Each login creates a session key in Redis (`session:<sid>`) with a TTL equal to the token lifetime. `GET /me` requires both a valid JWT and a live Redis session, so sessions can be revoked server-side by deleting the key. Profile data is cached in Redis (`user:<id>`).
- **Dependencies:** PostgreSQL and Redis are assumed to be provided externally (managed services or existing in-cluster deployments). Their connection strings go in the secret.
- **Build and deploy:** `docker build -t registry.example.com/auth-service:1.0.0 .`, push the image, update the image reference in `k8s/deployment.yaml`, then `kubectl apply -f k8s/`. Apply `namespace.yaml` first.
- **Production hardening:** Replace `create_all` with Alembic migrations, add rate limiting on `/login`, and add a logout endpoint and admin-driven session revocation if needed. The current code does not implement these.