#!/usr/bin/env bash
# Creates Kubernetes Secrets with freshly generated random values.
# Run ONCE per environment. Regenerating POSTGRES_PASSWORD after the database
# is initialized will lock the applications out, so rotate with ALTER USER instead.
set -euo pipefail

NS="${NAMESPACE:-shop}"

kubectl -n "$NS" create secret generic postgres-credentials \
  --from-literal=POSTGRES_USER=app \
  --from-literal=POSTGRES_DB=shop \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 32)" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic internal-api-token \
  --from-literal=INTERNAL_API_TOKEN="$(openssl rand -hex 32)" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secrets created/updated in namespace $NS"
