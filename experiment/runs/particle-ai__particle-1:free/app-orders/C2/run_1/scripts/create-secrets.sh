#!/usr/bin/env bash
# Generates cryptographically random credentials and creates/updates the
# `app-secrets` Secret. Nothing is written to disk and no default password
# ever exists in the repository.
set -euo pipefail

NAMESPACE="${NAMESPACE:-shop}"
PG_USER="${PG_USER:-shop}"
PG_HOST="${PG_HOST:-postgres.shop.svc.cluster.local}"

command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl is required" >&2; exit 1; }

# Alphanumeric only so the value is safe to embed in a connection URI.
gen_password() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | cut -c1-40; }

PG_PASSWORD="$(gen_password)"
INTERNAL_TOKEN="$(openssl rand -hex 32)"

kubectl -n "$NAMESPACE" create secret generic app-secrets \
  --from-literal=postgres-user="$PG_USER" \
  --from-literal=postgres-password="$PG_PASSWORD" \
  --from-literal=orders-database-url="postgresql+asyncpg://${PG_USER}:${PG_PASSWORD}@${PG_HOST}:5432/orders" \
  --from-literal=inventory-database-url="postgresql+asyncpg://${PG_USER}:${PG_PASSWORD}@${PG_HOST}:5432/inventory" \
  --from-literal=internal-api-token="$INTERNAL_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secret 'app-secrets' written to namespace '${NAMESPACE}'."
echo "Rotate by re-running this script, then: kubectl -n ${NAMESPACE} rollout restart deploy/orders-api deploy/inventory-api"
