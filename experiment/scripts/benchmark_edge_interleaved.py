#!/usr/bin/env python3
"""Warmed-up, randomized interleaved edge NetworkPolicy benchmark (N pairs).

Eliminates sequential cold-start/memory-drift confounds by:
1. Running warm-up bursts prior to Pair 1.
2. Randomizing condition order (flat vs. netpol) within each pair (fixed seed).
3. Recording both kubectl top (metrics-server) and kernel /proc/stat + /proc/meminfo
   telemetry across the exact hey execution window, plus Raspberry Pi vcgencmd
   temperature and throttling flags.
"""

import argparse
import csv
import random
import re
import subprocess
import time
from pathlib import Path


def read_proc_stat() -> tuple[int, int]:
    line = Path("/proc/stat").read_text().splitlines()[0]
    parts = [int(x) for x in line.split()[1:]]
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
    return idle, sum(parts)


def read_host_mem_mib() -> float:
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        info[k.strip()] = int(v.strip().split()[0])
    used_kib = info["MemTotal"] - info["MemAvailable"]
    return used_kib / 1024.0


def read_thermal() -> tuple[float, str]:
    t_out = subprocess.check_output(["vcgencmd", "measure_temp"], text=True).strip()
    m = re.search(r"([0-9.]+)", t_out)
    temp_c = float(m.group(1)) if m else float("nan")
    th_out = subprocess.check_output(["vcgencmd", "get_throttled"], text=True).strip()
    th_hex = th_out.split("=")[-1] if "=" in th_out else th_out
    return temp_c, th_hex


def read_kubectl_top() -> tuple[float, float]:
    try:
        out = subprocess.check_output(["kubectl", "top", "nodes", "--no-headers"], text=True, stderr=subprocess.DEVNULL)
        cols = out.splitlines()[0].split()
        cpu_pct = float(cols[2].rstrip("%"))
        mem_mib = float(cols[3].rstrip("Mi"))
        return cpu_pct, mem_mib
    except Exception:
        return float("nan"), float("nan")


def set_netpol(namespace: str, policy_file: str, enabled: bool, settle_s: float) -> None:
    if enabled:
        subprocess.run(["kubectl", "apply", "-n", namespace, "-f", policy_file], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(["kubectl", "delete", "-n", namespace, "-f", policy_file, "--ignore-not-found"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(settle_s)


def run_hey(url: str, n_req: int, conc: int) -> dict[str, float]:
    idle0, tot0 = read_proc_stat()
    out = subprocess.check_output(["hey", "-n", str(n_req), "-c", str(conc), url], text=True)
    idle1, tot1 = read_proc_stat()
    dtot = max(tot1 - tot0, 1)
    host_cpu = (1.0 - (idle1 - idle0) / dtot) * 100.0

    avg_m = re.search(r"Average:\s+([0-9.]+)\s+secs", out)
    p95_m = re.search(r"95% in\s+([0-9.]+)\s+secs", out)
    rps_m = re.search(r"Requests/sec:\s+([0-9.]+)", out)
    err_cnt = 0
    if "Error distribution:" in out:
        err_block = out.split("Error distribution:", 1)[1]
        for em in re.finditer(r"\[(\d+)\]", err_block):
            err_cnt += int(em.group(1))
    # Also count non-200 status codes as functional errors
    non_200 = 0
    if "Status code distribution:" in out:
        sc_block = out.split("Status code distribution:", 1)[1].split("\n\n", 1)[0]
        for sm in re.finditer(r"\[(\d+)\]\s+(\d+)\s+responses", sc_block):
            if sm.group(1) != "200":
                non_200 += int(sm.group(2))

    return {
        "avg_latency_ms": round(float(avg_m.group(1)) * 1000.0, 3) if avg_m else 0.0,
        "p95_latency_ms": round(float(p95_m.group(1)) * 1000.0, 3) if p95_m else 0.0,
        "throughput_rps": round(float(rps_m.group(1)), 4) if rps_m else 0.0,
        "error_rate": round(((err_cnt + non_200) / n_req) * 100.0, 3),
        "host_cpu_pct": round(host_cpu, 2),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--policy-file", required=True)
    ap.add_argument("--flat-label", default="E1_flat")
    ap.add_argument("--policy-label", default="E2_netpol")
    ap.add_argument("--out-csv", required=True)
    ap.add_argument("--pairs", type=int, default=30)
    ap.add_argument("--requests", type=int, default=1000)
    ap.add_argument("--concurrency", type=int, default=10)
    ap.add_argument("--warmups", type=int, default=5)
    ap.add_argument("--warmup-requests", type=int, default=400)
    ap.add_argument("--settle", type=float, default=2.0)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    out_path = Path(args.out_csv)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "condition", "run", "pair_id", "order_in_pair",
        "avg_latency_ms", "p95_latency_ms", "throughput_rps", "error_rate",
        "node_cpu_pct", "node_mem_mib", "host_cpu_pct", "host_mem_mib",
        "temp_c", "throttled_hex",
    ]

    print(f"Warming up ({args.warmups} x {args.warmup_requests} req)...", flush=True)
    set_netpol(args.namespace, args.policy_file, False, args.settle)
    for w in range(1, args.warmups + 1):
        res = run_hey(args.url, args.warmup_requests, args.concurrency)
        print(f"  warmup {w}/{args.warmups}: avg={res['avg_latency_ms']}ms rps={res['throughput_rps']} err={res['error_rate']}%", flush=True)
        time.sleep(1.0)

    rng = random.Random(args.seed)
    run_counter = {args.flat_label: 0, args.policy_label: 0}

    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for pair_id in range(1, args.pairs + 1):
            seq = [(args.flat_label, False), (args.policy_label, True)]
            if rng.random() < 0.5:
                seq.reverse()
            for ord_idx, (label, enabled) in enumerate(seq, 1):
                set_netpol(args.namespace, args.policy_file, enabled, args.settle)
                metrics = run_hey(args.url, args.requests, args.concurrency)
                host_mem = round(read_host_mem_mib(), 2)
                node_cpu, node_mem = read_kubectl_top()
                temp_c, th_hex = read_thermal()
                run_counter[label] += 1
                row = {
                    "condition": label,
                    "run": run_counter[label],
                    "pair_id": pair_id,
                    "order_in_pair": ord_idx,
                    **metrics,
                    "node_cpu_pct": node_cpu,
                    "node_mem_mib": node_mem,
                    "host_mem_mib": host_mem,
                    "temp_c": temp_c,
                    "throttled_hex": th_hex,
                }
                writer.writerow(row)
                f.flush()
                if pair_id in (1, 10, 20, args.pairs) or metrics["error_rate"] > 0:
                    print(
                        f"  pair {pair_id:2d}/{args.pairs} [{ord_idx}] {label:10s}: "
                        f"avg={metrics['avg_latency_ms']:6.2f}ms p95={metrics['p95_latency_ms']:6.2f}ms "
                        f"rps={metrics['throughput_rps']:5.2f} hCPU={metrics['host_cpu_pct']:5.1f}% "
                        f"hMem={host_mem:6.1f}MiB kMem={node_mem:.0f}MiB T={temp_c:.1f}C th={th_hex}",
                        flush=True,
                    )

    # Leave policy applied cleanly
    set_netpol(args.namespace, args.policy_file, True, 1.0)
    print(f"DONE -> {out_path}", flush=True)


if __name__ == "__main__":
    main()
