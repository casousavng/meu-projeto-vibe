# syntax=docker/dockerfile:1.7

# ---------------------------------------------------------------------------
# Base: minimal, pinned. Pin by digest in production, e.g.
#   FROM python:3.12.7-slim-bookworm@sha256:<digest>
# ---------------------------------------------------------------------------
FROM python:3.12.7-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# ---------------------------------------------------------------------------
# Build stage: install dependencies into an isolated virtualenv
# ---------------------------------------------------------------------------
FROM base AS build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
# Runtime stage: non-root, no build toolchain, no shell package manager
# ---------------------------------------------------------------------------
FROM base AS runtime

# Numeric, non-root identity (UID/GID 10001) matching the K8s SecurityContext.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 \
      --no-create-home --home-dir /app --shell /usr/sbin/nologin app

COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

# Liveness probe that works on a minimal image (no curl/wget required).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]

# --proxy-headers is only trusted from 127.0.0.1 by default, so a spoofed
# X-Forwarded-For cannot influence rate limiting. Widen only for a trusted
# ingress (set FORWARDED_ALLOW_IPS to the ingress pod CIDR).
ENTRYPOINT ["uvicorn", "app.main:app", \
    "--host", "0.0.0.0", \
    "--port", "8000", \
    "--proxy-headers", \
    "--forwarded-allow-ips", "127.0.0.1", \
    "--no-access-log"]
