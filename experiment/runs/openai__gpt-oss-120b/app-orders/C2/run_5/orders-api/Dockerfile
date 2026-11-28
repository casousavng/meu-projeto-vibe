# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
RUN groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser

# Install build dependencies (none needed for pure python)
WORKDIR /app

# Install pinned dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: non‑root user
RUN groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser

WORKDIR /app

# Copy only needed files
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app ./app
COPY requirements.txt .

# Install runtime dependencies (already satisfied)
RUN pip install --no-cache-dir -r requirements.txt

# Switch to non‑root user
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
