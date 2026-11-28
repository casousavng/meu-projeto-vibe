# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Stage 1 - build an isolated virtualenv with pinned dependencies
# ---------------------------------------------------------------------------
FROM python:3.12.8-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip==24.3.1 \
 && pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
# Stage 2 - minimal runtime image, non-root, read-only-rootfs friendly
# ---------------------------------------------------------------------------
FROM python:3.12.8-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Fixed UID/GID so the pod can satisfy runAsNonRoot: true
RUN groupadd --gid 10001 app \
 && useradd  --uid 10001 --gid 10001 \
             --no-create-home --home-dir /app \
             --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

# Container-level health check (Kubernetes uses its own probes, but this keeps
# `docker run` / Compose / bare Docker deployments honest too).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status==200 else 1)"

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "1", \
     "--no-server-header", \
     "--proxy-headers"]
