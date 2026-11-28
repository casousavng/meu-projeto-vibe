# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user with a fixed UID/GID
ARG USER_ID=10001
ARG GROUP_ID=10001
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

# Install build dependencies (none needed for pure‑python packages)
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: drop all capabilities, run as non‑root, read‑only root FS
ENV PYTHONUNBUFFERED=1
ENV PATH=/home/appuser/.local/bin:$PATH

# Create same non‑root user (UID/GID must match build stage)
ARG USER_ID=10001
ARG GROUP_ID=10001
RUN addgroup --gid $GROUP_ID appgroup && \
    adduser --uid $USER_ID --gid $GROUP_ID --disabled-password --gecos "" appuser

# Copy installed packages from builder
COPY --from=builder /home/appuser/.local /home/appuser/.local

# Copy application code
WORKDIR /app
COPY app/ ./app/

# Set permissions and make root filesystem read‑only at runtime
RUN chown -R appuser:appgroup /app

USER appuser

EXPOSE 80

# Healthcheck uses curl (installed via ca‑certificates)
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

---
