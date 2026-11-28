# syntax=docker/dockerfile:1
FROM python:3.12-slim

# Create a non‑root user
RUN addgroup --system ordersapp && adduser --system --ingroup ordersapp ordersapp

# Install dependencies
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY main.py .
COPY healthcheck.py .

# Switch to non‑root user
USER ordersapp

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
