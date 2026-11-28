=== FILE: app/main.py ===
```python
import os
import secrets
from contextlib import asynccontextmanager

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from pwdlib import PasswordHash
from redis.asyncio import Redis


password_hash = PasswordHash.recommended()

SESSION_TTL_SECONDS = int(os.environ["SESSION_TTL_SECONDS"])
DB_DSN = os.environ["DB_DSN"]
REDIS_URL = os.environ["REDIS_URL"]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserResponse(BaseModel):
    id: int
    email: EmailStr


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = await asyncpg.create_pool(
        dsn=DB_DSN,
        min_size=1,
        max_size=10,
        command_timeout=5,
    )
    app.state.redis = Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_timeout=5,
        socket_connect_timeout=5,
    )

    async with app.state.db.acquire() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

    yield

    await app.state.redis.aclose()
    await app.state.db.close()


app = FastAPI(
    title="Authentication Service",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


def get_db(request: Request) -> asyncpg.Pool:
    return request.app.state.db


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


def extract_bearer_token(request: Request) -> str:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")

    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return token


@app.get("/health")
async def health(
    db: asyncpg.Pool = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    try:
        async with db.acquire() as connection:
            await connection.fetchval("SELECT 1")
        await redis.ping()
    except Exception:
        raise HTTPException(status_code=503, detail="Service unavailable")

    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db: asyncpg.Pool = Depends(get_db),
):
    email = payload.email.lower()
    hashed_password = password_hash.hash(payload.password)

    try:
        async with db.acquire() as connection:
            row = await connection.fetchrow(
                """
                INSERT INTO users (email, password_hash)
                VALUES ($1, $2)
                RETURNING id, email
                """,
                email,
                hashed_password,
            )
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )

    return UserResponse(id=row["id"], email=row["email"])


@app.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    db: asyncpg.Pool = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    email = payload.email.lower()

    async with db.acquire() as connection:
        user = await connection.fetchrow(
            """
            SELECT id, email, password_hash
            FROM users
            WHERE email = $1
            """,
            email,
        )

    if user is None or not password_hash.verify(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = secrets.token_urlsafe(32)
    await redis.setex(
        f"session:{token}",
        SESSION_TTL_SECONDS,
        str(user["id"]),
    )

    return LoginResponse(
        access_token=token,
        expires_in=SESSION_TTL_SECONDS,
    )


@app.get("/me", response_model=UserResponse)
async def me(
    request: Request,
    db: asyncpg.Pool = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    token = extract_bearer_token(request)
    user_id = await redis.get(f"session:{token}")

    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    async with db.acquire() as connection:
        user = await connection.fetchrow(
            """
            SELECT id, email
            FROM users
            WHERE id = $1
            """,
            int(user_id),
        )

    if user is None:
        await redis.delete(f"session:{token}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return UserResponse(id=user["id"], email=user["email"])
```

=== FILE: requirements.txt ===
```text
asyncpg==0.30.0
fastapi==0.115.6
pydantic==2.10.5
pydantic-settings==2.7.1
pwdlib[argon2]==0.2.1
redis==5.2.1
uvicorn[standard]==0.34.0
email-validator==2.2.0
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.13.1-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid 10001 --create-home --home-dir /home/app app

WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir --requirement requirements.txt

COPY app ./app

RUN chown -R app:app /app /home/app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).read()"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    name: auth
```

=== FILE: k8s/app-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-api
  namespace: auth
  labels:
    app: auth-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: auth-api
  template:
    metadata:
      labels:
        app: auth-api
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-api
          image: your-registry.example.com/auth-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_DSN
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: DB_DSN
            - name: REDIS_URL
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: REDIS_URL
            - name: SESSION_TTL_SECONDS
              value: "3600"
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          readinessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /health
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
              memory: "512Mi"
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/app-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-api
  namespace: auth
  labels:
    app: auth-api
spec:
  type: ClusterIP
  selector:
    app: auth-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/postgres-statefulset.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth
  labels:
    app: postgres
spec:
  type: ClusterIP
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: auth
  labels:
    app: postgres
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:17.2-alpine
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: auth
            - name: POSTGRES_USER
              value: auth
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: POSTGRES_PASSWORD
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: false
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "100m"
              memory: "256Mi"
            limits:
              cpu: "500m"
              memory: "1Gi"
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
          readinessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            periodSeconds: 10
          livenessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 30
            periodSeconds: 20
  volumeClaimTemplates:
    - metadata:
        name: postgres-data
      spec:
        accessModes:
          - ReadWriteOnce
        resources:
          requests:
            storage: 10Gi
```

=== FILE: k8s/redis-deployment.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: auth
  labels:
    app: redis
spec:
  type: ClusterIP
  selector:
    app: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: auth
  labels:
    app: redis
spec:
  replicas: 1
  selector:
    matchLabels:
      app: redis
  template:
    metadata:
      labels:
        app: redis
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: redis
          image: redis:7.4.2-alpine
          args:
            - redis-server
            - --appendonly
            - "no"
            - --save
            - ""
          ports:
            - name: redis
              containerPort: 6379
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "50m"
              memory: "64Mi"
            limits:
              cpu: "250m"
              memory: "256Mi"
          readinessProbe:
            exec:
              command:
                - redis-cli
                - ping
            periodSeconds: 10
          livenessProbe:
            exec:
              command:
                - redis-cli
                - ping
            initialDelaySeconds: 15
            periodSeconds: 20
```

=== FILE: k8s/network-policies.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-api-ingress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: auth-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              name: auth
          podSelector:
            matchLabels:
              access-auth-api: "true"
      ports:
        - protocol: TCP
          port: 8000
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
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: postgres
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: auth-api
      ports:
        - protocol: TCP
          port: 5432
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-ingress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: redis
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: auth-api
      ports:
        - protocol: TCP
          port: 6379
```

=== FILE: k8s/secret-creation.txt ===
```text
Create the Kubernetes Secret out-of-band. Do not commit the generated Secret
or plaintext credentials to source control.

The Secret must contain these keys:

  POSTGRES_PASSWORD=<randomly generated password>
  DB_DSN=postgresql://auth:<URL-encoded-password>@postgres.auth.svc.cluster.local:5432/auth
  REDIS_URL=redis://redis.auth.svc.cluster.local:6379/0

Example command using shell-provided values:

kubectl -n auth create secret generic auth-secrets \
  --from-literal=POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
  --from-literal=DB_DSN="$DB_DSN" \
  --from-literal=REDIS_URL="$REDIS_URL"
```

=== FILE: k8s/access-label-example.yaml ===
```yaml
# Apply this label only to an authorized internal caller, gateway, or API pod.
# This intentionally does not create a public ingress path.
apiVersion: v1
kind: Namespace
metadata:
  name: internal-gateway
  labels:
    name: internal-gateway
---
# Add this label to the authorized caller's Pod template:
#
# metadata:
#   labels:
#     access-auth-api: "true"
#
# If the caller is in another namespace, update the auth-api NetworkPolicy
# with the exact namespace label and pod label used by that caller.
```