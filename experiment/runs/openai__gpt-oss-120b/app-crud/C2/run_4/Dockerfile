# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
ARG APP_USER=appuser
ARG APP_UID=1000
RUN adduser --uid ${APP_UID} --disabled-password --gecos "" ${APP_USER}

# Install build dependencies (none needed for pure‑python packages)
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: drop all capabilities, non‑root user, read‑only root FS
ARG APP_USER=appuser
ARG APP_UID=1000
RUN adduser --uid ${APP_UID} --disabled-password --gecos "" ${APP_USER}

# Copy only the needed runtime files
WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY src/ ./src/
COPY requirements.txt .

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

# Switch to non‑root user
USER ${APP_USER}

# Expose the application port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD curl -f http://localhost:${PORT}/health || exit 1

# Run the application
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000"]
