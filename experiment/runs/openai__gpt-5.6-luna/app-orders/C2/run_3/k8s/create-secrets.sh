#!/usr/bin/env bash
set -euo pipefail

: "${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD before running this script}"
: "${INTERNAL_AUTH_TOKEN:?Set INTERNAL_AUTH_TOKEN before running this script}"

kubectl -n commerce create secret generic commerce-secrets \
  --from-literal=POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
  --from-literal=INTERNAL_AUTH_TOKEN="$INTERNAL_AUTH_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -
