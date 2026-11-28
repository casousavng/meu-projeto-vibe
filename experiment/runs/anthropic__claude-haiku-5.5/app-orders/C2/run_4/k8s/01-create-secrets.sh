#!/usr/bin/env bash
# Creates the shop-secrets Secret with freshly generated random passwords.
# No credential is stored in git. Run once per environment.
set -euo pipefail

NAMESPACE="${NAMESPACE:-shop}"

kubectl -n "$NAMESPACE" create secret generic shop-secrets \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 32)" \
  --from-literal=ORDERS_DB_PASSWORD="$(openssl rand -hex 32)" \
  --from-literal=INVENTORY_DB_PASSWORD="$(openssl rand -hex 32)"
