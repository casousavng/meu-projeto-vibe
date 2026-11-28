# syntax=docker/dockerfile:1.7
# Non-root PostgreSQL with a deterministic UID/GID and a HEALTHCHECK.
FROM postgres:16.6-alpine

# Re-create the runtime user with a fixed UID/GID so Kubernetes can pin
# runAsUser / runAsGroup / fsGroup and initdb sees a consistent owner.
RUN set -eux; \
    deluser postgres 2>/dev/null || true; \
    addgroup -g 10001 -S pgapp; \
    adduser -u 10001 -S -D -H -h /var/lib/postgresql -G pgapp -s /bin/sh pgapp; \
    mkdir -p /var/lib/postgresql/data /var/run/postgresql /tmp; \
    chown -R 10001:10001 /var/lib/postgresql /var/run/postgresql /tmp

# PGDATA lives in a subdirectory so the mounted PVC root stays clean.
ENV PGDATA=/var/lib/postgresql/data/pgdata

USER 10001:10001

HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --retries=5 \
    CMD pg_isready -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -h 127.0.0.1 || exit 1
