**=== FILE: app/main.py ===**
```python
#!/usr/bin/env python3
import os
from datetime import datetime, timedelta
from typing import Optional

import asyncpg
import aioredis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, Field, validator

# ----------------------------------------------------------------------
# Configuration (environment variables – populated from Kubernetes Secrets)
# ----------------------------------------------------------------------
POSTGRES_DSN = (
    f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}"
    f"@{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT')}/{os.getenv('POSTGRES_DB')}"
)
REDIS_DSN = f"redis://:{os.getenv('REDIS_PASSWORD', '')}@{os.getenv('REDIS_HOST')}:{os.getenv('REDIS_PORT')}/0"

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
if not JWT_SECRET_KEY:
    raise RuntimeError("JWT_SECRET_KEY must be set")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15"))

# ----------------------------------------------------------------------
# Security utilities
# ----------------------------------------------------------------------
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)

async def decode_access_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        return payload
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
        ) from exc

# ----------------------------------------------------------------------
# Pydantic models
# ----------------------------------------------------------------------
class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50, regex=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(..., min_length=8)

class UserLogin(BaseModel):
    username: str
    password: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class UserOut(BaseModel):
    id: int
    username: str

# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Service")

# ----------------------------------------------------------------------
# Database & Redis connection pools (created on startup)
# ----------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    app.state.pg_pool = await asyncpg.create_pool(dsn=POSTGRES_DSN, min_size=1, max_size=5)
    app.state.redis = await aioredis.from_url(REDIS_DSN, decode_responses=True)

@app.on_event("shutdown")
async def shutdown():
    await app.state.pg_pool.close()
    await app.state.redis.close()

# ----------------------------------------------------------------------
# Helper functions
# ----------------------------------------------------------------------
async def get_user_by_username(username: str) -> Optional[asyncpg.Record]:
    async with app.state.pg_pool.acquire() as conn:
        return await conn.fetchrow(
            "SELECT id, username, password_hash FROM users WHERE username = $1", username
        )

async def create_user(username: str, password_hash: str) -> asyncpg.Record:
    async with app.state.pg_pool.acquire() as conn:
        return await conn.fetchrow(
            """
            INSERT INTO users (username, password_hash)
            VALUES ($1, $2)
            RETURNING id, username
            """,
            username,
            password_hash,
        )

# ----------------------------------------------------------------------
# Endpoints
# ----------------------------------------------------------------------
@app.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(user: UserCreate):
    existing = await get_user_by_username(user.username)
    if existing:
        raise HTTPException(status_code=400, detail="Username already taken")
    password_hash = get_password_hash(user.password)
    new_user = await create_user(user.username, password_hash)
    return UserOut(id=new_user["id"], username=new_user["username"])

@app.post("/login", response_model=TokenResponse)
async def login(form: UserLogin):
    db_user = await get_user_by_username(form.username)
    if not db_user or not verify_password(form.password, db_user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    access_token = create_access_token({"sub": str(db_user["id"]), "username": db_user["username"]})
    # Store token in Redis with TTL matching JWT expiry
    await app.state.redis.setex(
        f"token:{access_token}", ACCESS_TOKEN_EXPIRE_MINUTES * 60, "valid"
    )
    return TokenResponse(access_token=access_token)

async def get_current_user(token: str = Depends(oauth2_scheme)):
    payload = await decode_access_token(token)
    # Verify token exists in Redis (session cache)
    token_key = f"token:{token}"
    exists = await app.state.redis.get(token_key)
    if not exists:
        raise HTTPException(status_code=401, detail="Token expired or revoked")
    user_id = int(payload.get("sub"))
    username = payload.get("username")
    return {"id": user_id, "username": username}

@app.get("/me", response_model=UserOut)
async def read_me(current_user: dict = Depends(get_current_user)):
    return UserOut(id=current_user["id"], username=current_user["username"])

@app.get("/health")
async def health():
    # Simple health check – ensure DB and Redis are reachable
    try:
        async with app.state.pg_pool.acquire() as conn:
            await conn.execute("SELECT 1")
        await app.state.redis.ping()
    except Exception:
        raise HTTPException(status_code=503, detail="Unhealthy")
    return {"status": "ok"}
```

---

**=== FILE: requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
aioredis==2.0.1
passlib[bcrypt]==1.7.4
python-jose[cryptography]==3.3.0
pydantic==2.6.1
```

---

**=== FILE: Dockerfile ===**
```dockerfile
# --------------------------------------------------------------
# Minimal, non‑root container for the FastAPI auth service
# --------------------------------------------------------------
FROM python:3.11-slim AS builder

# Create a non‑root user with a fixed UID/GID
ARG APP_USER=appuser
ARG APP_UID=1000
ARG APP_GID=1000
RUN addgroup --gid ${APP_GID} ${APP_USER} \
    && adduser --uid ${APP_UID} --gid ${APP_GID} --disabled-password --gecos "" ${APP_USER}

# Install build dependencies (none needed for pure‑Python)
WORKDIR /app

# Install pinned dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# --------------------------------------------------------------
# Runtime stage
# --------------------------------------------------------------
FROM python:3.11-slim

# Copy the non‑root user from the builder stage
ARG APP_USER=appuser
ARG APP_UID=1000
ARG APP_GID=1000
RUN addgroup --gid ${APP_GID} ${APP_USER} \
    && adduser --uid ${APP_UID} --gid ${APP_GID} --disabled-password --gecos "" ${APP_USER}

# Copy installed packages and application code
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY app /app

WORKDIR /app

ENV PYTHONUNBUFFERED=1
ENV PORT=8000

# Use non‑root user
USER ${APP_USER}

EXPOSE 8000

# Healthcheck – hit the /health endpoint
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD curl -f http://localhost:${PORT}/health || exit 1

# Run the ASGI server
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

**=== FILE: k8s/secret.yaml ===**
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secret
type: Opaque
stringData:
  POSTGRES_HOST: "postgres"
  POSTGRES_PORT: "5432"
  POSTGRES_DB: "authdb"
  POSTGRES_USER: "auth_user"
  POSTGRES_PASSWORD: "REPLACE_WITH_STRONG_PASSWORD"
  REDIS_HOST: "redis"
  REDIS_PORT: "6379"
  REDIS_PASSWORD: "REPLACE_WITH_STRONG_PASSWORD"
  JWT_SECRET_KEY: "REPLACE_WITH_RANDOM_256_BIT_KEY"
  JWT_ALGORITHM: "HS256"
  ACCESS_TOKEN_EXPIRE_MINUTES: "15"
```

> **Note:** Replace the placeholder passwords and JWT secret with securely generated values before applying.

---

**=== FILE: