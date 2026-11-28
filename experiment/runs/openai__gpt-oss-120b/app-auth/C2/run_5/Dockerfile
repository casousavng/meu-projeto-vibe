# ---- Build stage ----
FROM python:3.11-slim AS builder

# Install build dependencies (only needed for compiling some wheels)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Create non‑root user
ARG APP_USER=appuser
ARG APP_UID=10001
RUN adduser --uid ${APP_UID} --disabled-password --gecos "" ${APP_USER}

# Copy only the needed files from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
COPY app /app

WORKDIR /app

# Use non‑root user
USER ${APP_USER}

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/healthz || exit 1

# Run the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
