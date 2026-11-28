=== FILE: requirements.txt ===
```txt
fastapi==0.110.0
uvicorn[standard]==0.29.0
asyncpg==0.29.0
aioredis==2.0.1
python-jose==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.7.0
```

=== FILE: Dockerfile ===
```dockerfile
# Use minimal base image
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV APP_HOME=/app

# Create non‑root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Create app directory
WORKDIR $APP_HOME

# Copy requirements first for caching
COPY requirements.txt .

# Install dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY ./app $APP_HOME/app

# Ensure ownership
RUN chown -R appuser:appgroup $APP_HOME

# Switch to non‑root user
USER appuser

# Expose application port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: .dockerignore ===
```txt
__pycache__
*.pyc
*.pyo
*.pyd
*.db
*.sqlite
.env
```

=== FILE: app/main.py ===
```python
from fastapi import FastAPI
from app.routers import auth_router, me_router, health_router
from app.database import init_db_pool
from app.redis_cache import init_redis_pool
import os

app = FastAPI(title="Auth Service")

# Initialize database and redis pools on startup
@app.on_event("startup")
async def startup_event():
    await init_db_pool()
    await init_redis_pool()

# Close pools on shutdown
@app.on_event("shutdown")
async def shutdown_event():
    await app.state.db_pool.close()
    await app.state.redis.close()

# Include routers
app.include_router(auth_router)
app.include_router(me_router)
app.include_router(health_router)
```

