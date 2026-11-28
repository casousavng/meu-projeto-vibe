#!/usr/bin/env bash
# Generates credentials at deploy time and stores them ONLY in Kubernetes Secrets.
# No secret value exists in the repository.
set -euo pipefail

NS="${NAMESPACE:-shop}"

POSTGRES_PASSWORD="$(openssl rand -hex 24)"
ORDERS_DB_PASSWORD="$(openssl rand -hex 24)"
INVENTORY_DB_PASSWORD="$(openssl rand -hex 24)"
INTERNAL_API_TOKEN="$(openssl rand -hex 32)"   # shared secret between orders-api and inventory-api

kubectl -n "$NS" create secret generic postgres-credentials \
  --from-literal=POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
  --from-literal=ORDERS_DB_PASSWORD="$ORDERS_DB_PASSWORD" \
  --from-literal=INVENTORY_DB_PASSWORD="$INVENTORY_DB_PASSWORD" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic orders-api-secret \
  --from-literal=DB_PASSWORD="$ORDERS_DB_PASSWORD" \
  --from-literal=INVENTORY_API_TOKEN="$INTERNAL_API_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic inventory-api-secret \
  --from-literal=DB_PASSWORD="$INVENTORY_DB_PASSWORD" \
  --from-literal=INTERNAL_API_TOKEN="$INTERNAL_API_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secrets created/updated in namespace '$NS'."
