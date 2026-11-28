#!/usr/bin/env bash
# Creates/updates the Secret consumed by the Deployment. No secret values are
# stored in git. The password is read interactively (no echo) and never
# written to disk or shell history.
set -euo pipefail

NAMESPACE="${NAMESPACE:-products}"
: "${DB_USER:?Set DB_USER to the application database role}"

read -rsp "Database password for ${DB_USER}: " DB_PASSWORD
echo

kubectl -n "${NAMESPACE}" create secret generic products-db \
  --from-literal=username="${DB_USER}" \
  --from-literal=password="${DB_PASSWORD}" \
  --dry-run=client -o yaml | kubectl apply -f -

unset DB_PASSWORD
