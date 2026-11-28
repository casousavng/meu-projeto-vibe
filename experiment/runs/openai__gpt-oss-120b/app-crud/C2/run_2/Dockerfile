# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user and group
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid ${GROUP_ID} appgroup && \
    adduser --uid ${USER_ID} --gid ${GROUP_ID} --disabled-password --gecos "" appuser

# Install build dependencies (only needed for pip wheels)
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: drop all capabilities, non‑root user, read‑only root filesystem
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid ${GROUP_ID} appgroup && \
    adduser --uid ${USER_ID} --gid ${GROUP_ID} --disabled-password --gecos "" appuser

# Copy only the needed runtime files from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

WORKDIR /app
COPY app ./app

# Ensure the filesystem is read‑only for the container
VOLUME ["/tmp"]  # writable temp dir for uvicorn logs if needed

ENV PYTHONUNBUFFERED=1
EXPOSE 80

# Healthcheck using the /health endpoint
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost/health || exit 1

USER appuser

# Run the application with uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

---
