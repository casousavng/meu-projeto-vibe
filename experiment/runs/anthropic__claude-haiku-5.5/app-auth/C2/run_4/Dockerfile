# syntax=docker/dockerfile:1.7
# Pin the base image by digest in production, e.g.:
#   FROM python:3.12-slim-bookworm@sha256:<digest>
# Obtain the digest with: docker buildx imagetools inspect python:3.12-slim-bookworm

# ---- Build stage: resolve and install dependencies into a venv ----
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage: minimal image, no build tooling, non-root ----
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Dedicated unprivileged user/group with a fixed numeric UID/GID
# (numeric IDs let Kubernetes verify runAsNonRoot).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
        --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# Application code is owned by root and read-only to the app user.
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

# No curl in the slim image; probe with the Python standard library.
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
