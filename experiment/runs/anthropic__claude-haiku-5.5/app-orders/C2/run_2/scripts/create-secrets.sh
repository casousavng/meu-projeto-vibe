#!/usr/bin/env bash
# Generates random credentials and stores them ONLY in the cluster as a Secret.
# No secret values exist in the repository.
set -euo pipefail

NS="${NS:-shop}"

gen() {
  openssl rand -base64 48 | tr -d '/+=\n' | cut -c1-40
}

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic postgres-credentials \
  --from-literal=POSTGRES_PASSWORD="$(gen)" \
  --from-literal=ORDERS_DB_PASSWORD="$(gen)" \
  --from-literal=INVENTORY_DB_PASSWORD="$(gen)"

echo "Secret postgres-credentials created in namespace $NS."
