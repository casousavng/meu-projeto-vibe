#!/usr/bin/env bash
set -euo pipefail

# Multi-tool DevSecOps static scanner for generated run directories.
# Usage: ./scan_artifacts.sh <target_dir> <output_dir>

TARGET_DIR="${1:?Usage: $0 <target_dir> <output_dir>}"
OUT_DIR="${2:?Usage: $0 <target_dir> <output_dir>}"

mkdir -p "$OUT_DIR"

echo "[1/4] Running Trivy FS (vuln, secret, misconfig)..."
if command -v trivy >/dev/null 2>&1; then
  trivy fs --scanners vuln,secret,misconfig --severity MEDIUM,HIGH,CRITICAL \
    --format json --output "$OUT_DIR/trivy-fs.json" "$TARGET_DIR" || true
  trivy config --severity MEDIUM,HIGH,CRITICAL \
    --format json --output "$OUT_DIR/trivy-config.json" "$TARGET_DIR" || true
else
  echo "WARN: trivy not installed, skipping."
fi

echo "[2/4] Running Semgrep (Python + OWASP)..."
if command -v semgrep >/dev/null 2>&1; then
  semgrep scan --config auto --json --output "$OUT_DIR/semgrep.json" "$TARGET_DIR" || true
else
  echo "WARN: semgrep not installed, skipping."
fi

echo "[3/4] Running Checkov (IaC / Dockerfile / Kubernetes)..."
if command -v checkov >/dev/null 2>&1; then
  checkov -d "$TARGET_DIR" -o json --output-file-path "$OUT_DIR" || true
else
  echo "WARN: checkov not installed, skipping."
fi

echo "[4/4] Done. Reports saved in $OUT_DIR"
