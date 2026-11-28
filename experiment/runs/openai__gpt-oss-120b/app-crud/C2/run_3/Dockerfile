# ---- Build stage ----
FROM python:3.11-slim AS builder

# Install build dependencies (only needed for compiling asyncpg)
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Create a non‑root user and group
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN groupadd -g ${GROUP_ID} appgroup && \
    useradd -m -u ${USER_ID} -g ${GROUP_ID} -s /usr/sbin/nologin appuser

# Install Python dependencies into a virtual environment
ENV VIRTUAL_ENV=/opt/venv
RUN python -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Copy the virtual environment from the builder
COPY --from=builder /opt/venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# Create the same non‑root user (same UID/GID as builder)
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN groupadd -g ${GROUP_ID} appgroup && \
    useradd -m -u ${USER_ID} -g ${GROUP_ID} -s /usr/sbin/nologin appuser

# Set working directory
WORKDIR /app

# Copy application code
COPY app/ ./app/

# Ensure files are owned by the non‑root user
RUN chown -R appuser:appgroup /app

# Switch to non‑root user
USER appuser

# Expose the port FastAPI will run on
EXPOSE 8000

# Healthcheck used by Docker/K8s
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
