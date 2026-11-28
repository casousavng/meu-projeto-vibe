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
