# Use minimal base image
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV APP_HOME=/app

# Create non‑root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Create app directory
WORKDIR $APP_HOME

# Copy requirements first for caching
COPY requirements.txt .

# Install dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY ./app $APP_HOME/app

# Ensure ownership
RUN chown -R appuser:appgroup $APP_HOME

# Switch to non‑root user
USER appuser

# Expose application port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
