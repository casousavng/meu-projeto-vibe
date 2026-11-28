# Use the official lightweight Python image.
FROM python:3.11-slim

# Set environment variables.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install system dependencies.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create a non-root user.
RUN useradd -m appuser
WORKDIR /app
COPY --chown=appuser:appuser . /app

# Install Python dependencies.
RUN pip install --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Switch to non-root user.
USER appuser

# Expose the port FastAPI runs on.
EXPOSE 80

# Command to run the application.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
