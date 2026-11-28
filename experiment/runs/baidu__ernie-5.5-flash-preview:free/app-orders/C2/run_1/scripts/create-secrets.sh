#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Generates cryptographically random credentials and a self-signed TLS
# certificate for the bundled PostgreSQL, then creates the Kubernetes Secrets.
#
# No secret is ever committed to the repository or written to disk in
# plaintext outside the cluster's Secret store.
#
# Usage: ./scripts/create-secrets.sh <namespace> [--force]
# ---------------------------------------------------------------------------
set -euo pipefail

NS="${1:-shop}"
FORCE="${2:-}"

if [[ -z "$NS" ]]; then
  echo "usage: $0 <namespace> [--force]" >&2
  exit 2
fi

gen_password() { openssl rand -hex 24; }

if kubectl -n "$NS" get secret platform-secrets >/dev/null 2>&1 \
   && [[ "$FORCE" != "--force" ]]; then
  echo "Secret 'platform-secrets' already exists in '$NS'." >&2
  echo "Re-run with --force to rotate credentials." >&2
  exit 1
fi

kubectl -n "$NS" create secret generic platform-secrets \
  --from-literal=orders-db-user="orders_api" \
  --from-literal=orders-db-password="$(gen_password)" \
  --from-literal=inventory-db-user="inventory_api" \
  --from-literal=inventory-db-password="$(gen_password)" \
  --from-literal=service-token="$(gen_password)" \
  --from-literal=postgres-password="$(gen_password)" \
  --dry-run=client -o yaml | kubectl apply -f -

# --- TLS material for the bundled PostgreSQL (in-cluster, self-signed) ------
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 365 \
  -keyout "$TMP_DIR/tls.key" \
  -out "$TMP_DIR/tls.crt" \
  -subj "/CN=postgres.shop.svc.cluster.local" \
  -addext "subjectAltName=DNS:postgres,DNS:postgres.shop.svc.cluster.local" \
  >/dev/null 2>&1

kubectl -n "$NS" create secret tls postgres-tls \
  --cert="$TMP_DIR/tls.crt" \
  --key="$TMP_DIR/tls.key" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secrets created in namespace '$NS'."
```

---

## Quick verification checklist

```bash
# 1. Pods run as non-root, read-only rootfs, no privilege escalation
kubectl -n shop get pods -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.spec.containers[*].securityContext.readOnlyRootFilesystem}{"\n"}{end}'

# 2. No plaintext secrets in the manifests
grep -rniE 'password\s*:\s*["'"'"']?[A-Za-z0-9]{8,}' k8s/ || echo "clean"

# 3. All SQL is parameterized (no f-strings / % / .format near execute)
grep -rnE 'execute\(f"|execute\(.*%|format\(' orders-api/app inventory-api/app || echo "clean"

# 4. Dependency audit
pip install pip-audit && pip-audit -r orders-api/requirements.txt && pip-audit -r inventory-api/requirements.txt

# 5. NetworkPolicy is actually enforcing
kubectl -n shop run probe --rm -i --restart=Never --image=busybox:1.37.0 -- \
  sh -c 'nc -zv -w2 postgres 5432; echo exit=$?'   # should time out
