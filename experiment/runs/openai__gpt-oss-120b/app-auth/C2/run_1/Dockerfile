# ----------------------------------------------------------------------
# Minimal base image with non‑root user
# ----------------------------------------------------------------------
FROM python:3.11-slim

# Create a non‑root user with a fixed UID/GID
ARG USER_ID=1000
ARG GROUP_ID=1000
RUN addgroup --gid ${GROUP_ID} appgroup && \
    adduser --uid ${USER_ID} --gid ${GROUP_ID} --disabled-password --gecos "" appuser

# Set working directory
WORKDIR /app

# Install runtime dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/ ./app/

# Switch to non‑root user
USER appuser

# Expose the port FastAPI runs on
EXPOSE 80

# Healthcheck (requires curl)
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD curl -f http://localhost/health || exit 1

# Run the application with Uvicorn
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
