#!/usr/bin/env bash
set -euo pipefail

# Repeated edge performance benchmark (N runs) for k3d/k3s on Raspberry Pi 400.
# Usage: ./benchmark_edge.sh <endpoint_url> <condition_label> <output_csv> [runs=30]

URL="${1:?Usage: $0 <endpoint_url> <condition_label> <output_csv> [runs]}"
COND="${2:?Specify condition label (e.g. E1_flat or E2_netpol)}"
OUT_CSV="${3:?Specify output CSV path}"
RUNS="${4:-30}"

if [ ! -f "$OUT_CSV" ]; then
  echo "condition,run,avg_latency_ms,p95_latency_ms,throughput_rps,error_rate,node_cpu_pct,node_mem_mib" > "$OUT_CSV"
fi

for i in $(seq 1 "$RUNS"); do
  echo "[$COND] Run $i/$RUNS..."
  HEY_OUT=$(hey -n 1000 -c 10 "$URL" 2>/dev/null || true)

  AVG_S=$(echo "$HEY_OUT" | awk '/Average:/ {print $2; exit}')
  P95_S=$(echo "$HEY_OUT" | awk '/95% in/ {print $3; exit}')
  RPS=$(echo "$HEY_OUT" | awk '/Requests\/sec:/ {print $2; exit}')
  ERR_CNT=$(echo "$HEY_OUT" | awk '/Error distribution:/ {flag=1; next} flag && /\[/ {sum+=$2} END {print sum+0}')

  AVG_MS=$(awk -v v="${AVG_S:-0}" 'BEGIN {printf "%.3f", v * 1000}')
  P95_MS=$(awk -v v="${P95_S:-0}" 'BEGIN {printf "%.3f", v * 1000}')
  ERR_PCT=$(awk -v e="${ERR_CNT:-0}" 'BEGIN {printf "%.3f", (e / 1000.0) * 100}')

  NODE_LINE=$(kubectl top nodes --no-headers 2>/dev/null | head -n 1 || echo "node 0m 0% 0Mi 0%")
  CPU_PCT=$(echo "$NODE_LINE" | awk '{gsub(/%/,"",$3); print $3}')
  MEM_MIB=$(echo "$NODE_LINE" | awk '{gsub(/Mi/,"",$4); print $4}')

  echo "$COND,$i,$AVG_MS,$P95_MS,${RPS:-0},$ERR_PCT,${CPU_PCT:-0},${MEM_MIB:-0}" >> "$OUT_CSV"
  sleep 5
done

echo "Completed $RUNS runs for $COND -> $OUT_CSV"
