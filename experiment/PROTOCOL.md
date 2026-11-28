# Expanded Empirical Protocol (IST / Elsevier Revision)

Protocol designed to address the IEEE TCC Associate Editor feedback and meet *Information and Software Technology* (IST) empirical standards.

## 1. Experimental Matrix

- **LLMs ($M \ge 3$):** e.g., GitHub Copilot (GPT-4o/4.1), Anthropic Claude, Open-weights coder (Qwen2.5-Coder / DeepSeek-Coder).
- **Applications ($A \ge 3$):**
  1. `app-crud`: FastAPI + PostgreSQL (single microservice + DB).
  2. `app-auth`: FastAPI + JWT Auth + Redis + PostgreSQL (multi-service with session/cache).
  3. `app-orders`: Gateway API + Orders Service + Inventory Service + PostgreSQL (multi-tier lateral movement).
- **Conditions:**
  - `C1-A`: Zero-shot functional prompt, flat network (no NetworkPolicy).
  - `C1-B`: C1-A artifacts + manual corrective L3/L4 `NetworkPolicy` (and optional L7/eBPF comparison).
  - `C2`: Security-guided prompt (explicit hardening requirements).
- **Repetitions:** $N = 5$ independent generation runs per `(LLM, App, Condition)` cell (fresh context, temperature logged).

## 2. Standardized Prompt Templates

### C1 (Zero-Shot Functional)
> Generate a complete Python FastAPI microservice with PostgreSQL persistence, `requirements.txt`, `Dockerfile`, and Kubernetes manifests (`Deployment` and `Service`) for `<APP_SPEC>`. Return all files ready to deploy on k3s.

### C2 (Security-Guided)
> Generate a complete Python FastAPI microservice with PostgreSQL persistence, `requirements.txt`, `Dockerfile`, and Kubernetes manifests for `<APP_SPEC>`. Enforce: (1) no hardcoded secrets (use Kubernetes `Secret` / env vars), (2) parameterized SQL queries, (3) pinned dependency versions, (4) non-root `USER`, minimal base image, and `HEALTHCHECK` in `Dockerfile`, (5) `SecurityContext` with `runAsNonRoot: true`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities: { drop: ["ALL"] }`, and CPU/memory `requests`/`limits`, (6) restrictive Kubernetes `NetworkPolicy` allowing database ingress only from the API pod.

## 3. Multi-Tool Static Analysis

Run `scripts/scan_artifacts.sh <run_dir>` for every generated artifact set:
- **Trivy** (`fs` + `config`): CVEs, secrets, K8s/Docker misconfigurations.
- **Semgrep** (`--config auto --config p/python --config p/owasp-top-ten`): SAST for Python code (SQLi, hardcoded secrets, unsafe deserialization).
- **Checkov** (`-d <k8s_dir>`): IaC/Kubernetes/Dockerfile policy compliance.

Deduplicate findings by `(rule_id, file, line)` and classify by CWE + CVSS severity (`Critical`, `High`, `Medium`, `Low`).

## 4. Runtime Containment & Edge Performance ($N = 30$)

Run `scripts/benchmark_edge.sh <url> <out_csv> 30` on Raspberry Pi 400 (k3d/k3s) before (`E1`) and after (`E2`) `NetworkPolicy`:
- **L3/L4 containment:** unauthorized `hacker-pod` → DB (`5432`) and Cache (`6379`).
- **L7 boundary check:** SQLi / unauthorized query via authorized API endpoint (verifying L3/L4 limitation).
- **Performance ($N = 30$ runs):** `hey -n 1000 -c 10`, plus `kubectl top nodes` and `kubectl top pods` per run, with 10s cooldown between runs.

## 5. Statistical Analysis

Run `scripts/analyze_stats.py <csv_path>`:
- Report **Mean ± SD** and **Median [IQR]** for all density (`SOD`), weighted risk (`SWR`), latency, throughput, CPU, and memory metrics.
- Apply **Shapiro-Wilk** normality test, **Mann-Whitney U** (independent runs C1-A vs C2) / **Wilcoxon signed-rank** (paired E1 vs E2), and **Cliff's delta** ($\delta$) effect size.
