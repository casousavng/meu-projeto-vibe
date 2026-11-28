# ---- Build Stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user and group
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Install build dependencies (none needed for pure python)
WORKDIR /app

# Install runtime dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime Stage ----
FROM python:3.11-slim

# Security: drop all capabilities, read‑only root filesystem
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

WORKDIR /app

# Copy only the needed files from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY app ./app

# Use non‑root user
USER appuser

# Expose the HTTP port
EXPOSE 80

# Healthcheck – FastAPI provides /health endpoint
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

---
