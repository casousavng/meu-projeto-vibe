=== FILE: app/__init__.py ===

```python
```

=== FILE: app/config.py ===

```python
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    redis_url: str = "redis://localhost:6379/0"

    # Required: must be supplied via environment / secret store.
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "auth-service"
    access_token_ttl_minutes: int = 60

    user_cache_ttl_seconds: int = 60
    # Set to False in production and run migrations (e.g. Alembic) as a separate Job.
    auto_create_tables: bool = True


settings = Settings()
```

=== FILE: app/database.py ===

```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


engine = create_async_engine(
    settings.database_url,
    pool_size=10,
    max_overflow=10,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
```

=== FILE: app/models.py ===

```python
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: app/schemas.py ===

```python
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field


def _bcrypt_safe(value: str) -> str:
    # bcrypt only considers the first 72 bytes; reject longer input explicitly.
    if len(value.encode("utf-8")) > 72:
        raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
    return value


Password = Annotated[str, AfterValidator(_bcrypt_safe)]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: Annotated[Password, Field(min_length=8)]
    full_name: str | None = Field(default=None, max_length=255)


class LoginRequest(BaseModel):
    email: EmailStr
    password: Password


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str | None
    is_active: bool
    created_at: datetime
```

=== FILE: app/security.py ===

```python
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from app.config import settings


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def issue_access_token(user_id: str) -> tuple[str, str, int]:
    """Returns (token, jti, ttl_seconds)."""
    now = datetime.now(timezone.utc)
    ttl = timedelta(minutes=settings.access_token_ttl_minutes)
    jti = uuid.uuid4().hex
    claims: dict[str, Any] = {
        "sub": user_id,
        "jti": jti,
        "iat": now,
        "exp": now + ttl,
        "iss": settings.jwt_issuer,
    }
    token = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, jti, int(ttl.total_seconds())


def decode_access_token(token: str) -> dict[str, Any]:
    """Raises jwt.PyJWTError subclasses on any validation failure."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iat", "sub", "jti", "iss"]},
    )
```

=== FILE: app/cache.py ===

```python
from redis.asyncio import Redis

from app.config import settings
from app.schemas import UserOut


redis_client = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
)


def _session_key(jti: str) -> str:
    return f"session:{jti}"


def _user_key(user_id: str) -> str:
    return f"user:{user_id}"


async def store_session(jti: str, user_id: str, ttl_seconds: int) -> None:
    await redis_client.set(_session_key(jti), user_id, ex=ttl_seconds)


async def get_session_user_id(jti: str) -> str | None:
    return await redis_client.get(_session_key(jti))


async def get_cached_user(user_id: str) -> UserOut | None:
    raw = await redis_client.get(_user_key(user_id))
    if raw is None:
        return None
    return UserOut.model_validate_json(raw)


async def set_cached_user(user: UserOut) -> None:
    await redis_client.set(
        _user_key(str(user.id)),
        user.model_dump_json(),
        ex=settings.user_cache_ttl_seconds,
    )
```

=== FILE: app/dependencies.py ===

```python
import uuid

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import get_cached_user, get_session_user_id, set_cached_user
from app.database import get_db
from app.models import User
from app.schemas import UserOut
from app.security import decode_access_token


bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    if credentials is None:
        raise _unauthorized()

    try:
        claims = decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise _unauthorized()

    # The Redis session is the source of truth for revocation/expiry.
    user_id = await get_session_user_id(claims["jti"])
    if user_id is None or user_id != claims["sub"]:
        raise _unauthorized()

    cached = await get_cached_user(user_id)
    if cached is not None:
        if not cached.is_active:
            raise _unauthorized()
        return cached

    result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise _unauthorized()

    user_out = UserOut.model_validate(user)
    await set_cached_user(user_out)
    return user_out
```

=== FILE: app/routes.py ===

```python
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import store_session
from app.config import settings
from app.database import get_db
from app.dependencies import get_current_user
from app.models import User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import hash_password, issue_access_token, verify_password


router = APIRouter()

# Used to equalize timing when the email does not exist, preventing user enumeration.
_DUMMY_HASH = hash_password("timing-equalizer-password")


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)) -> UserOut:
    user = User(
        email=body.email.lower(),
        password_hash=hash_password(body.password),
        full_name=body.full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenResponse:
    result = await db.execute(select(User).where(User.email == body.email.lower()))
    user = result.scalar_one_or_none()

    invalid = HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "Invalid email or password",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if user is None:
        verify_password(body.password, _DUMMY_HASH)
        raise invalid

    if not verify_password(body.password, user.password_hash):
        raise invalid

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account is disabled")

    token, jti, ttl = issue_access_token(str(user.id))
    await store_session(jti, str(user.id), ttl)

    return TokenResponse(
        access_token=token,
        expires_in=settings.access_token_ttl_minutes * 60,
    )


@router.get("/me", response_model=UserOut)
async def me(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    return current_user
```

=== FILE: app/main.py ===

```python
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import redis_client
from app.config import settings
from app.database import Base, engine, get_db
from app import models  # noqa: F401  (register models with metadata)
from app.routes import router


logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.auto_create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("database schema ensured")
    yield
    await redis_client.aclose()
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.include_router(router)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", tags=["ops"])
async def readyz(db: AsyncSession = Depends(get_db)) -> dict[str, str]:
    try:
        await db.execute(text("SELECT 1"))
        await redis_client.ping()
    except Exception:
        logger.exception("readiness check failed")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "dependencies unavailable")
    return {"status": "ready"}
```

=== FILE: requirements.txt ===

```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
sqlalchemy==2.0.35
asyncpg==0.29.0
redis==5.1.1
pydantic==2.9.2
pydantic-settings==2.5.2
email-validator==2.2.0
pyjwt==2.9.0
bcrypt==4.2.0
```

=== FILE: Dockerfile ===

```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
```

=== FILE: k8s/configmap.yaml ===

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  labels:
    app: auth-service
data:
  APP_NAME: "auth-service"
  LOG_LEVEL: "INFO"
  JWT_ALGORITHM: "HS256"
  JWT_ISSUER: "auth-service"
  ACCESS_TOKEN_TTL_MINUTES: "60"
  USER_CACHE_TTL_SECONDS: "60"
  AUTO_CREATE_TABLES: "false"
  REDIS_URL: "redis://redis.data.svc.cluster.local:6379/0"
```

=== FILE: k8s/secret.yaml ===

```yaml
# Placeholder only. Do not commit real values. In production, source this
# from External Secrets Operator, Sealed Secrets, or your cloud secret manager.
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  labels:
    app: auth-service
type: Opaque
stringData:
  DATABASE_URL: "postgresql+asyncpg://auth:CHANGE_ME@postgres.data.svc.cluster.local:5432/auth"
  JWT_SECRET: "CHANGE_ME_TO_A_RANDOM_64_CHAR_STRING_AT_LEAST_32_CHARS"
```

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
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app: auth-service
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app: auth-service
    spec:
      terminationGracePeriodSeconds: 30
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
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
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/service.yaml ===

```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  labels:
    app: auth-service
spec:
  type: ClusterIP
  selector:
    app: auth-service
  ports:
    - name: http
      port: 80
      targetPort: http
```

=== FILE: k8s/hpa.yaml ===

```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: auth-service
  labels:
    app: auth-service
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
  labels:
    app: auth-service
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app: auth-service
```

---

**Design notes**

- **Passwords** are hashed with bcrypt (cost 12). Inputs over 72 bytes are rejected rather than silently truncated.
- **Tokens** are signed JWTs (HS256) carrying a `jti`. Each login writes `session:<jti>` to Redis with a TTL matching the token lifetime. `/me` requires both a valid signature and a live Redis session, so sessions can be revoked by deleting the key.
- **User profile caching**: `/me` caches the user record in Redis (`user:<id>`) for `USER_CACHE_TTL_SECONDS` to avoid a Postgres read on every request.
- **Enumeration resistance**: login performs a dummy bcrypt check when the email is unknown, so response timing does not reveal which emails exist.
- **Schema management**: `create_all` runs at startup for local development. In production, set `AUTO_CREATE_TABLES=false` and manage schema with Alembic migrations run as a Job, since concurrent replicas can race on DDL.

**Running locally**

```bash
export DATABASE_URL=postgresql+asyncpg://auth:auth@localhost:5432/auth
export REDIS_URL=redis://localhost:6379/0
export JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
pip install -r requirements.txt
uvicorn app.main:app --reload
```