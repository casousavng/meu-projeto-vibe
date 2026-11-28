=== FILE: app/main.py ===
```python
from fastapi import FastAPI, HTTPException, Depends, Header
from pydantic import BaseModel, EmailStr
from typing import Optional
import redis
import psycopg2
from psycopg2.extras import RealDictCursor
import hashlib
import secrets
import json
import time

app = FastAPI(title="Auth Microservice")

# Configuration
DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/authdb"
REDIS_URL = "redis://localhost:6379/0"
TOKEN_EXPIRY_SECONDS = 3600  # 1 hour

# Initialize Redis client
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

def get_db_connection():
    """Create a new database connection."""
    return psycopg2.connect(DATABASE_URL)

def hash_password(password: str) -> str:
    """Hash a password using SHA-256 with salt."""
    salt = secrets.token_hex(16)
    hashed = hashlib.sha256((salt + password).encode()).hexdigest()
    return f"{salt}${hashed}"

def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored hash."""
    try:
        salt, hashed = stored_hash.split("$", 1)
        computed = hashlib.sha256((salt + password).encode()).hexdigest()
        return secrets.compare_digest(computed, hashed)
    except Exception:
        return False

def generate_token() -> str:
    """Generate a secure random token."""
    return secrets.token_urlsafe(32)

def store_token_in_redis(token: str, user_id: int, expiry: int = TOKEN_EXPIRY_SECONDS):
    """Store token in Redis with expiry."""
    redis_client.setex(f"token:{token}", expiry, str(user_id))

def get_user_id_from_token(token: str) -> Optional[int]:
    """Retrieve user ID from Redis using token."""
    user_id_str = redis_client.get(f"token:{token}")
    if user_id_str:
        return int(user_id_str)
    return None

def invalidate_token(token: str):
    """Remove token from Redis."""
    redis_client.delete(f"token:{token}")

# Pydantic Models
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    username: str

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class UserResponse(BaseModel):
    id: int
    email: str
    username: str

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

# Dependencies
def get_current_user(authorization: Optional[str] = Header(None)) -> dict:
    """Dependency to get current user from token."""
    if not authorization:
        raise HTTPException(status_code=401, detail="Missing Authorization header")
    
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid authorization format")
    
    token = parts[1]
    user_id = get_user_id_from_token(token)
    
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    
    # Fetch user from database
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, email, username FROM users WHERE id = %s", (user_id,))
            user = cur.fetchone()
            if not user:
                raise HTTPException(status_code=404, detail="User not found")
            return dict(user)
    finally:
        conn.close()

# Initialize database
def init_db():
    """Initialize database schema."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    email VARCHAR(255) UNIQUE NOT NULL,
                    username VARCHAR(100) UNIQUE NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
        conn.commit()
    finally:
        conn.close()

@app.on_event("startup")
def startup_event():
    """Initialize database on startup."""
    init_db()

# Endpoints
@app.post("/register", response_model=UserResponse, status_code=201)
def register(request: RegisterRequest):
    """Register a new user."""
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Check if user already exists
            cur.execute("SELECT id FROM users WHERE email = %s OR username = %s", 
                       (request.email, request.username))
            if cur.fetchone():
                raise HTTPException(status_code=400, detail="User already exists")
            
            # Hash password
            password_hash = hash_password(request.password)
            
            # Insert user
            cur.execute("""
                INSERT INTO users (email, username, password_hash) 
                VALUES (%s, %s, %s) 
                RETURNING id, email, username
            """, (request.email, request.username, password_hash))
            user = cur.fetchone()
            conn.commit()
            return dict(user)
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Registration failed: {str(e)}")
    finally:
        conn.close()

@app.post("/login", response_model=TokenResponse)
def login(request: LoginRequest):
    """Login and get access token."""
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT id, password_hash FROM users WHERE email = %s", 
                       (request.email,))
            user = cur.fetchone()
            
            if not user or not verify_password(request.password, user["password_hash"]):
                raise HTTPException(status_code=401, detail="Invalid credentials")
            
            # Generate and store token
            token = generate_token()
            store_token_in_redis(token, user["id"])
            
            return TokenResponse(access_token=token)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Login failed: {str(e)}")
    finally:
        conn.close()

@app.get("/me", response_model=UserResponse)
def get_me(current_user: dict = Depends(get_current_user)):
    """Get current user profile."""
    return UserResponse(
        id=current_user["id"],
        email=current_user["email"],
        username=current_user["username"]
    )

@app.get("/health")
def health_check():
    """Health check endpoint."""
    return {"status": "healthy"}
```

=== FILE: requirements.txt ===
```
fastapi==0.104.1
uvicorn[standard]==0.24.0
psycopg2-binary==2.9.9
redis==5.0.1
pydantic[email]==2.5.2
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/ ./app/

# Set environment variables
ENV PYTHONUNBUFFERED=1

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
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
          image: auth-service:latest
          ports:
            - containerPort: 8000
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: auth-db-credentials
                  key: database-url
            - name: REDIS_URL
              valueFrom:
                secretKeyRef:
                  name: auth-redis-credentials
                  key: redis-url
          resources:
            requests:
              memory: "128Mi"
              cpu: "100m"
            limits:
              memory: "256Mi"
              cpu: "5