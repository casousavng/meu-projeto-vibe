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
