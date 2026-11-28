#!/usr/bin/env bash
# Generates random credentials and stores them in Kubernetes Secrets.
# No secret material is ever written to disk or committed to git.
set -euo pipefail

NS="${NAMESPACE:-orders-system}"
DB_USER="${POSTGRES_USER:-app}"
ORDERS_DB="${ORDERS_DB:-orders}"
INVENTORY_DB="${INVENTORY_DB:-inventory}"

command -v kubectl >/dev/null || { echo "kubectl is required" >&2; exit 1; }
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 1; }

# Alphanumeric-only password so it is safe inside a postgresql:// URL.
gen_password() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40; }
gen_token()    { openssl rand -hex 32; }

DB_PASSWORD="$(gen_password)"
INTERNAL_TOKEN="$(gen_token)"

apply_secret() {
  local name="$1"; shift
  kubectl -n "$NS" create secret generic "$name" "$@" \
    --dry-run=client -o yaml | kubectl apply -f -
}

apply_secret postgres-credentials \
  --from-literal=POSTGRES_PASSWORD="$DB_PASSWORD"

apply_secret orders-api-secrets \
  --from-literal=DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@postgres:5432/${ORDERS_DB}" \
  --from-literal=INTERNAL_API_TOKEN="$INTERNAL_TOKEN"

apply_secret inventory-api-secrets \
  --from-literal=DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@postgres:5432/${INVENTORY_DB}" \
  --from-literal=INTERNAL_API_TOKEN="$INTERNAL_TOKEN"

echo "Secrets created in namespace ${NS}."
echo "NOTE: restart workloads after rotating secrets:"
echo "  kubectl -n ${NS} rollout restart deploy/orders-api deploy/inventory-api statefulset/postgres"
