**All files are provided below. Replace placeholder values (e.g., `<BASE64_ENCODED_...>`) with your actual secrets before applying the manifests.**

---

=== FILE: app/main.py ===
```python
import os
import uuid
from datetime import datetime, timedelta

import asyncpg
import redis.asyncio as redis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, BaseSettings, Field, validator

# -----------------------------
# Settings (populated from env)
# -----------------------------
class Settings(BaseSettings):
    POSTGRES_HOST: str = Field(..., env="POSTGRES_HOST")
    POSTGRES_PORT: int = Field(5432, env="POSTGRES_PORT")
    POSTGRES_DB: str = Field(..., env="POSTGRES_DB")
    POSTGRES_USER: str = Field(..., env="POSTGRES_USER")
    POSTGRES_PASSWORD: str = Field(..., env="POSTGRES_PASSWORD")

    REDIS_HOST: str = Field(..., env="REDIS_HOST")
    REDIS_PORT: int = Field(6379, env="REDIS_PORT")
    REDIS_PASSWORD: str | None = Field(None, env="REDIS_PASSWORD")

    JWT_SECRET_KEY: str = Field(..., env="JWT_SECRET_KEY")
    JWT_ALGORITHM: str = Field("HS256", env="JWT_ALGORITHM")
    JWT_EXPIRATION_SECONDS: int = Field(3600, env="JWT_EXPIRATION_SECONDS")

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()

# -----------------------------
# Crypto utilities
# -----------------------------
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


# -----------------------------
# JWT utilities
# -----------------------------
def create_access_token(user_id: uuid.UUID) -> str:
    expire = datetime.utcnow() + timedelta(seconds=settings.JWT_EXPIRATION_SECONDS)
    to_encode = {"sub": str(user_id), "exp": expire}
    return jwt.encode(to_encode, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


async def decode_access_token(token: str) -> uuid.UUID:
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
        user_id = uuid.UUID(payload.get("sub"))
        return user_id
    except (JWTError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")


# -----------------------------
# Database & Redis connections
# -----------------------------
async def get_pg_pool() -> asyncpg.Pool:
    if not hasattr(get_pg_pool, "pool"):
        get_pg_pool.pool = await asyncpg.create_pool(
            host=settings.POSTGRES_HOST,
            port=settings.POSTGRES_PORT,
            database=settings.POSTGRES_DB,
            user=settings.POSTGRES_USER,
            password=settings.POSTGRES_PASSWORD,
            min_size=1,
            max_size=5,
        )
    return get_pg_pool.pool


async def get_redis() -> redis.Redis:
    if not hasattr(get_redis, "client"):
        get_redis.client = redis.Redis(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            password=settings.REDIS_PASSWORD,
            decode_responses=True,
        )
    return get_redis.client


# -----------------------------
# Pydantic models
# -----------------------------
class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)

    @validator("username")
    def no_spaces(cls, v):
        if " " in v:
            raise ValueError("username must not contain spaces")
        return v


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: uuid.UUID
    username: str
    created_at: datetime


# -----------------------------
# FastAPI app
# -----------------------------
app = FastAPI(title="Auth Service")


@app.on_event("startup")
async def startup():
    # Ensure tables exist
    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id UUID PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            );
            """
        )


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest):
    user_id = uuid.uuid4()
    password_hash = hash_password(payload.password)

    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        try:
            await conn.execute(
                """
                INSERT INTO users (id, username, password_hash)
                VALUES ($1, $2, $3);
                """,
                user_id,
                payload.username,
                password_hash,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Username already exists")

    return UserResponse(id=user_id, username=payload.username, created_at=datetime.utcnow())


@app.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest):
    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, password_hash FROM users WHERE username = $1;
            """,
            payload.username,
        )
        if not row or not verify_password(payload.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials")

    token = create_access_token(row["id"])

    # Store token in Redis with TTL
    r = await get_redis()
    await r.setex(f"token:{token}", settings.JWT_EXPIRATION_SECONDS, str(row["id"]))

    return TokenResponse(access_token=token)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> UserResponse:
    token = credentials.credentials
    user_id = await decode_access_token(token)

    # Verify token exists in Redis (revocation possible)
    r = await get_redis()
    stored = await r.get(f"token:{token}")
    if stored != str(user_id):
        raise HTTPException(status_code=401, detail="Token not recognized")

    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, username, created_at FROM users WHERE id = $1;
            """,
            user_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="User not found")

    return UserResponse(id=row["id"], username=row["username"], created_at=row["created_at"])


@app.get("/me", response_model=UserResponse)
async def me(current_user: UserResponse = Depends(get_current_user)):
    return current_user
```

---

=== FILE: requirements.txt ===
```
fastapi==0.110.2
uvicorn[standard]==0.29.0
asyncpg==0.29.0
redis[hiredis]==5.0.3
python-jose[cryptography]==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.7.1
```
*All versions are pinned to releases without known critical CVEs as of the latest security advisories.*

---

=== FILE: Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Install build dependencies (only needed for compiling some wheels)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Create non‑root user
ARG APP_USER=appuser
ARG APP_UID=10001
RUN adduser --uid ${APP_UID} --disabled-password --gecos "" ${APP_USER}

# Copy only the needed files from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY app /app

WORKDIR /app

# Use non‑root user
USER ${APP_USER}

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/healthz || exit 1

# Run the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secret
type: Opaque
data:
  # Base64‑encoded values; replace with your own
  POSTGRES_HOST: <BASE64_ENCODED_HOST>
  POSTGRES_PORT: <BASE64_ENCODED_5432>
  POSTGRES_DB: <BASE64_ENCODED_DBNAME>
  POSTGRES_USER: <BASE64_ENCODED_USER>
  POSTGRES_PASSWORD: <BASE64_ENCODED_PASSWORD>
  REDIS_HOST: <BASE64_ENCODED_REDIS_HOST>
  REDIS_PORT: <BASE64_ENCODED_6379>
  REDIS_PASSWORD: <BASE64_ENCODED_REDIS_PASSWORD>   # optional, can be empty
  JWT_SECRET_KEY: <BASE64_ENCODED_RANDOM_256BIT_KEY>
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
          image: your-registry/auth-service:latest   # replace with your image reference
          ports:
            - containerPort: 8000
          envFrom:
            - secretRef:
                name: auth-service-secret
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 20
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
      securityContext:
        fsGroup: 10001
      restartPolicy: Always
```

---

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v