#!/usr/bin/env bash
# Creates Kubernetes Secrets with randomly generated values.
# No secret value exists in source control. Run once per cluster/namespace:
# regenerating the Postgres passwords after the data volume is initialized
# will lock the services out of the database.
set -euo pipefail

NS="${NS:-shop}"

gen_secret() {
  openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40
}

create_if_missing() {
  local name="$1"; shift
  if kubectl -n "$NS" get secret "$name" >/dev/null 2>&1; then
    echo "secret $name already exists, skipping"
    return
  fi
  kubectl -n "$NS" create secret generic "$name" "$@"
}

create_if_missing postgres-superuser \
  --from-literal=POSTGRES_PASSWORD="$(gen_secret)"

create_if_missing orders-db \
  --from-literal=DB_PASSWORD="$(gen_secret)"

create_if_missing inventory-db \
  --from-literal=DB_PASSWORD="$(gen_secret)"

create_if_missing internal-api-token \
  --from-literal=INTERNAL_API_TOKEN="$(openssl rand -hex 32)"

echo "Secrets ready in namespace $NS"
