**=== FILE: app/main.py ===**
```python
#!/usr/bin/env python3
import os
import uuid
from datetime import datetime, timedelta

import asyncpg
import redis.asyncio as redis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, Field, ValidationError

# ----------------------------------------------------------------------
# Configuration (environment variables – injected via Kubernetes Secret)
# ----------------------------------------------------------------------
DB_HOST = os.getenv("DB_HOST")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

REDIS_HOST = os.getenv("REDIS_HOST")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30

# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Service")

# ----------------------------------------------------------------------
# Security utilities
# ----------------------------------------------------------------------
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: timedelta | None = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    to_encode.update({"exp": expire, "jti": str(uuid.uuid4())})
    return jwt.encode(to_encode, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)

async def get_redis() -> redis.Redis:
    return redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)

# ----------------------------------------------------------------------
# Pydantic models
# ----------------------------------------------------------------------
class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50, regex=r"^\w+$")
    password: str = Field(..., min_length=8)

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class UserOut(BaseModel):
    id: int
    username: str

# ----------------------------------------------------------------------
# Database connection pool (created at startup)
# ----------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        min_size=1,
        max_size=5,
    )
    # Ensure users table exists
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username VARCHAR(50) UNIQUE NOT NULL,
                password_hash VARCHAR(255) NOT NULL,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
            );
            """
        )

@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()

# ----------------------------------------------------------------------
# Helper functions
# ----------------------------------------------------------------------
async def get_user_by_username(username: str):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, password_hash FROM users WHERE username = $1", username
        )
        return row

async def create_user(username: str, password: str):
    password_hash = get_password_hash(password)
    async with app.state.db_pool.acquire() as conn:
        try:
            await conn.execute(
                "INSERT INTO users (username, password_hash) VALUES ($1, $2)",
                username,
                password_hash,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Username already exists",
            )

async def verify_token_and_get_user(token: str):
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        username: str = payload.get("sub")
        jti: str = payload.get("jti")
        if username is None or jti is None:
            raise JWTError()
    except JWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    # Verify token is present in Redis (session cache)
    r = await get_redis()
    stored = await r.get(jti)
    if stored != username:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token revoked")
    user = await get_user_by_username(username)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user

# ----------------------------------------------------------------------
# Endpoints
# ----------------------------------------------------------------------
@app.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut)
async def register(user: UserCreate):
    await create_user(user.username, user.password)
    db_user = await get_user_by_username(user.username)
    return UserOut(id=db_user["id"], username=db_user["username"])

@app.post("/login", response_model=TokenResponse)
async def login(form_data: OAuth2PasswordRequestForm = Depends()):
    user = await get_user_by_username(form_data.username)
    if not user or not verify_password(form_data.password, user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    access_token = create_access_token(data={"sub": user["username"]})
    # Store token identifier (jti) in Redis with TTL
    payload = jwt.decode(access_token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    jti = payload["jti"]
    r = await get_redis()
    await r.setex(jti, ACCESS_TOKEN_EXPIRE_MINUTES * 60, user["username"])
    return TokenResponse(access_token=access_token)

@app.get("/me", response_model=UserOut)
async def read_me(token: str = Depends(oauth2_scheme)):
    user = await verify_token_and_get_user(token)
    return UserOut(id=user["id"], username=user["username"])

@app.get("/health")
async def health():
    return {"status": "ok"}
```

**=== FILE: requirements.txt ===**
```
fastapi==0.110.2
uvicorn[standard]==0.29.0
asyncpg==0.29.0
redis[hiredis]==5.0.3
python-jose[cryptography]==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.7.1
```

**=== FILE: Dockerfile ===**
```dockerfile
# ----------------------------------------------------------------------
# Build stage – minimal base image
# ----------------------------------------------------------------------
FROM python:3.11-slim AS base

# Create a non‑root user and group
RUN groupadd -r appgroup && useradd -r -g appgroup appuser

# Set working directory
WORKDIR /app

# Install OS dependencies (ca‑certificates for HTTPS)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Install Python dependencies (pinned versions)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/ ./app/

# Change ownership to non‑root user
RUN chown -R appuser:appgroup /app

# Switch to non‑root user
USER appuser

# Expose the port FastAPI runs on
EXPOSE 8000

# Healthcheck – uses the /health endpoint
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application with Uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

**=== FILE: k8s/secret.yaml ===**
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secret
type: Opaque
stringData:
  DB_HOST: "postgres"
  DB_PORT: "5432"
  DB_NAME: "authdb"
  DB_USER: "auth_user"
  DB_PASSWORD: "REPLACE_WITH_STRONG_PASSWORD"
  REDIS_HOST: "redis"
  REDIS_PORT: "6379"
  JWT_SECRET_KEY: "REPLACE_WITH_RANDOM_256_BIT_KEY"
```

**=== FILE: k8s/deployment.yaml ===**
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
          image: your-registry/auth-service:latest
          ports:
            - containerPort: 8000
          envFrom:
            - secretRef:
                name: auth-service-secret
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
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
            runAsUser: 1000          # UID of appuser in Dockerfile
            runAsGroup: 1000
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
      securityContext:
        fsGroup: 1000
```

**=== FILE: k8s/service.yaml ===**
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

**=== FILE: k8s/networkpolicy.yaml ===**
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-policy
  labels:
    app: auth-service
spec:
  podSelector:
    matchLabels:
      app: auth-service
  policyTypes:
    - Ingress
    - Egress
  # Allow inbound traffic only from pods that are part of the same namespace
  # and have the label `app: frontend` (or any other authorized consumer)
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: frontend
      ports:
        - protocol: TCP
          port: 8000
  # Allow egress to PostgreSQL and Redis services
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
    - to:
        - podSelector:
            matchLabels:
              app: redis
      ports:
        - protocol: TCP
          port: 6379
    # Allow DNS (optional, if using cluster DNS)
    - to:
        - namespaceSelector: {}
      ports:
        - protocol: UDP
          port: 53
```

**=== FILE: k8s/postgres-deployment.yaml ===**
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
 