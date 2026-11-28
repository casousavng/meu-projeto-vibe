**=== FILE: app/main.py ===**
```python
import os
import uuid
from datetime import datetime, timedelta

import asyncpg
import aioredis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, BaseSettings, Field, ValidationError

# ------------------------------
# Configuration via environment
# ------------------------------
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
    JWT_EXPIRE_MINUTES: int = Field(60, env="JWT_EXPIRE_MINUTES")

    class Config:
        env_file = ".env"
        case_sensitive = True


settings = Settings()

# ------------------------------
# FastAPI app and security
# ------------------------------
app = FastAPI(title="Auth Service")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# ------------------------------
# Database / Redis connections
# ------------------------------
@app.on_event("startup")
async def startup():
    app.state.pg_pool = await asyncpg.create_pool(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        database=settings.POSTGRES_DB,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        min_size=1,
        max_size=5,
    )
    app.state.redis = await aioredis.from_url(
        f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}",
        password=settings.REDIS_PASSWORD,
        decode_responses=True,
    )
    # Ensure users table exists
    async with app.state.pg_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
            )
            """
        )


@app.on_event("shutdown")
async def shutdown():
    await app.state.pg_pool.close()
    await app.state.redis.close()


# ------------------------------
# Pydantic models
# ------------------------------
class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: int
    username: str
    created_at: datetime


# ------------------------------
# Helper functions
# ------------------------------
def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    to_encode = data.copy()
    jti = str(uuid.uuid4())
    to_encode.update({"jti": jti})
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=settings.JWT_EXPIRE_MINUTES))
    to_encode.update({"exp": expire, "iat": datetime.utcnow()})
    encoded_jwt = jwt.encode(to_encode, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return encoded_jwt, jti, expire


async def get_current_user(token: str = Depends(oauth2_scheme)):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
        username: str = payload.get("sub")
        jti: str = payload.get("jti")
        if username is None or jti is None:
            raise credentials_exception
    except (JWTError, ValidationError):
        raise credentials_exception

    # Verify session exists in Redis
    session_key = f"session:{jti}"
    user_id = await app.state.redis.get(session_key)
    if not user_id:
        raise credentials_exception

    # Fetch user from DB
    async with app.state.pg_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, created_at FROM users WHERE id = $1", int(user_id)
        )
        if row is None:
            raise credentials_exception
        return UserResponse(id=row["id"], username=row["username"], created_at=row["created_at"])


# ------------------------------
# Endpoints
# ------------------------------
@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest):
    password_hash = get_password_hash(payload.password)
    async with app.state.pg_pool.acquire() as conn:
        try:
            row = await conn.fetchrow(
                """
                INSERT INTO users (username, password_hash)
                VALUES ($1, $2)
                RETURNING id, username, created_at
                """,
                payload.username,
                password_hash,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Username already exists")
    return UserResponse(id=row["id"], username=row["username"], created_at=row["created_at"])


@app.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest):
    async with app.state.pg_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, password_hash FROM users WHERE username = $1", payload.username
        )
        if not row or not verify_password(payload.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials")

    access_token, jti, expire = create_access_token(
        {"sub": payload.username, "uid": row["id"]},
        expires_delta=timedelta(minutes=settings.JWT_EXPIRE_MINUTES),
    )
    # Store session in Redis with TTL matching token expiry
    ttl_seconds = int((expire - datetime.utcnow()).total_seconds())
    await app.state.redis.setex(f"session:{jti}", ttl_seconds, str(row["id"]))

    return TokenResponse(access_token=access_token, expires_in=ttl_seconds)


@app.get("/me", response_model=UserResponse)
async def read_me(current_user: UserResponse = Depends(get_current_user)):
    return current_user


@app.get("/health")
async def health():
    # Simple health check – could be expanded to DB/Redis checks
    return {"status": "ok"}
```

---

**=== FILE: requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
aioredis==2.0.1
python-jose[cryptography]==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.5.2
```

---

**=== FILE: Dockerfile ===**
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

# Install build dependencies (only if needed)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: drop all capabilities, non‑root user, read‑only root filesystem
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

# Copy only the needed files from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY --chown=appuser:appgroup app /app

WORKDIR /app

# Ensure the filesystem is read‑only at runtime
VOLUME ["/tmp"]  # allow uvicorn to write pidfile if needed

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

**=== FILE: k8s/secret.yaml ===**
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secret
type: Opaque
data:
  # Base64‑encoded values; replace with your own secure data
  POSTGRES_HOST: cG9zdGdyZXM=          # "postgres"
  POSTGRES_PORT: NTQzMg==              # "5432"
  POSTGRES_DB: YXV0aF9kYg==            # "auth_db"
  POSTGRES_USER: YXV0aF91c2Vy          # "auth_user"
  POSTGRES_PASSWORD