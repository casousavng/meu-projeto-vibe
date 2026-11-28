#!/usr/bin/env bash
set -euo pipefail

# Point 5 extension: Cilium eBPF L7 HTTP policy benchmark on Raspberry Pi k3s/k3d.
# Requires Cilium CNI installed on the cluster (k3s --flannel-backend=none --disable-network-policy).
# Usage: ./benchmark_cilium_l7.sh <orders_url> <output_csv> [runs=30]

URL="${1:?Usage: $0 <orders_url> <output_csv> [runs]}"
OUT_CSV="${2:?Specify output CSV path}"
RUNS="${3:-30}"

kubectl apply -f "$(dirname "$0")/../multi-tier/cilium-l7-policy.yaml"
sleep 5

"$(dirname "$0")/benchmark_edge.sh" "$URL" "M3_cilium_l7" "$OUT_CSV" "$RUNS"
