# Auth service — deployment runbook

## 1. Build and push the image

```bash
docker build -t ghcr.io/your-org/auth-service:1.0.0 ./auth-service
docker push ghcr.io/your-org/auth-service:1.0.0
```

## 2. Create the namespace and non-secret config

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/postgres-initdb.yaml
```

## 3. Create the Secret (never commit real values)

```bash
kubectl -n auth-system create secret generic auth-secrets \
  --from-literal=JWT_SECRET="$(openssl rand -base64 48)" \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)" \
  --from-literal=REDIS_PASSWORD="$(openssl rand -base64 32)" \
  --from-literal=REDIS_URL="redis://:$(openssl rand -base64 32)@redis.auth-system.svc.cluster.local:6379/0" \
  --dry-run=client -o yaml | kubectl apply -f -
```

`k8s/secret.template.yaml` documents the required keys; it contains no usable
credentials and must not be applied as-is.

## 4. Apply the workloads and policies

```bash
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/redis.yaml
kubectl apply -f k8s/auth-service.yaml
kubectl apply -f k8s/networkpolicy.yaml
kubectl apply -f k8s/ingress.yaml   # optional
```

## 5. Verify

```bash
kubectl -n auth-system get pods,svc,networkpolicy
kubectl -n auth-system logs deploy/auth-service

# Smoke test through a port-forward (bypasses the ingress NetworkPolicy)
kubectl -n auth-system port-forward svc/auth-service 8000:8000 &
curl -s localhost:8000/healthz
curl -s -X POST localhost:8000/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"user@example.com","password":"correct-horse-battery-staple"}'
TOKEN=$(curl -s -X POST localhost:8000/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"user@example.com","password":"correct-horse-battery-staple"}' | jq -r .access_token)
curl -s localhost:8000/me -H "Authorization: Bearer $TOKEN"
```

## Operational notes

- **Kubelet probes.** Probes originate from the node. Most CNIs (Calico, Cilium
  defaults) permit host→pod traffic; if yours does not, add an ingress rule for
  the node CIDR on port 8000.
- **Postgres/Redis UIDs.** Both images run as UID/GID 999. Confirm with
  `docker run --rm <image> id <user>` before pinning `runAsUser`.
- **Storage.** The StatefulSet uses `volumeClaimTemplates`; a default
  StorageClass is required. Add backups — `emptyDir` is not used for PGDATA.
- **Supply chain.** Pin images by digest and generate a hash-pinned
  `requirements.lock` (`pip-compile --generate-hashes`). Run `pip-audit` and a
  container image scanner in CI.
- **Rate limiting.** `X-Forwarded-For` is trusted only from 127.0.0.1. If you
  terminate TLS at ingress-nginx and want per-client limits, set
  `--forwarded-allow-ips` to the ingress pod CIDR.
- **Account enumeration.** `/login` always returns the same 401 and performs a
  dummy bcrypt verification. `/register` returns 409 for duplicates, which does
  reveal existence; switch to a 202-always flow if that matters to you.
- **Token revocation.** Sessions live in Redis with a TTL equal to the access
  token lifetime. `sessions.revoke_all_sessions()` is available for a future
  "log out everywhere" endpoint.
