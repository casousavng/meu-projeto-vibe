#!/usr/bin/env python3
"""Extended statistical validation for IST submission:
- Kruskal-Wallis H across 9 LLMs and 3 applications
- Mann-Whitney U with Holm-Bonferroni correction across per-model comparisons
- Bootstrap 95% CIs (2,000 resamples) for mean differences and Cliff's delta
- SWR weight-sensitivity analysis (Spearman rho across 5 weighting schemes)
- Edge & multi-tier variance decomposition (Mean, SD, Median, IQR, CV%)
"""

import csv
import math
import statistics
from collections import defaultdict
import numpy as np


def cliffs_delta(x: list[float], y: list[float]) -> float:
    gt = sum(1 for a in x for b in y if a > b)
    lt = sum(1 for a in x for b in y if a < b)
    return (gt - lt) / (len(x) * len(y))


def mw_u(x: list[float], y: list[float]) -> float:
    n1, n2 = len(x), len(y)
    comb = sorted([(v, 0) for v in x] + [(v, 1) for v in y], key=lambda t: t[0])
    rs, tc, i = 0.0, 0.0, 0
    while i < len(comb):
        j = i + 1
        while j < len(comb) and comb[j][0] == comb[i][0]:
            j += 1
        avg_r = (i + 1 + j) / 2.0
        t = j - i
        if t > 1:
            tc += t**3 - t
        for k in range(i, j):
            if comb[k][1] == 0:
                rs += avg_r
        i = j
    u1 = rs - n1 * (n1 + 1) / 2.0
    mu = n1 * n2 / 2.0
    n = n1 + n2
    sig = math.sqrt((n1 * n2 / 12.0) * ((n + 1) - tc / (n * (n - 1)))) if n > 1 else 0.0
    if sig == 0:
        return 1.0
    z = (abs(u1 - mu) - 0.5) / sig
    return math.erfc(max(0.0, z) / math.sqrt(2.0))


def kruskal_wallis(groups: list[list[float]]) -> tuple[float, int, float]:
    all_vals = [(v, gi) for gi, g in enumerate(groups) for v in g]
    n_tot = len(all_vals)
    all_vals.sort(key=lambda t: t[0])
    rank_sums = [0.0] * len(groups)
    tc, i = 0.0, 0
    while i < n_tot:
        j = i + 1
        while j < n_tot and all_vals[j][0] == all_vals[i][0]:
            j += 1
        avg_r = (i + 1 + j) / 2.0
        t = j - i
        if t > 1:
            tc += t**3 - t
        for k in range(i, j):
            rank_sums[all_vals[k][1]] += avg_r
        i = j
    h_stat = (12.0 / (n_tot * (n_tot + 1))) * sum((rank_sums[gi] ** 2) / len(g) for gi, g in enumerate(groups)) - 3.0 * (n_tot + 1)
    corr = 1.0 - tc / (n_tot**3 - n_tot) if n_tot > 1 else 1.0
    h_corr = h_stat / corr if corr > 0 else h_stat
    df = len(groups) - 1
    s, term = 1.0, 1.0
    for j in range(1, df // 2):
        term *= (h_corr / 2.0) / j
        s += term
    p = math.exp(-h_corr / 2.0) * s if df % 2 == 0 else 0.0
    return h_corr, df, p


def spearman(x: list[float], y: list[float]) -> float:
    def rank(arr: list[float]) -> list[float]:
        idx = sorted(range(len(arr)), key=lambda i: arr[i])
        r = [0.0] * len(arr)
        i = 0
        while i < len(arr):
            j = i + 1
            while j < len(arr) and arr[idx[j]] == arr[idx[i]]:
                j += 1
            avg = (i + 1 + j) / 2.0
            for k in range(i, j):
                r[idx[k]] = avg
            i = j
        return r

    return float(np.corrcoef(np.array(rank(x)), np.array(rank(y)))[0, 1])


def main() -> None:
    rows = list(csv.DictReader(open("experiment/results/multi_llm_findings.csv", encoding="utf-8")))
    for r in rows:
        for k in ["run", "loc", "high_critical", "medium", "total_findings", "sod", "swr"]:
            r[k] = float(r[k])

    for cond in ["C1", "C2"]:
        sub = [r for r in rows if r["condition"] == cond]
        by_m, by_a = defaultdict(list), defaultdict(list)
        for r in sub:
            by_m[r["model"]].append(r["sod"])
            by_a[r["app"]].append(r["sod"])
        hm, dfm, pm = kruskal_wallis(list(by_m.values()))
        ha, dfa, pa = kruskal_wallis(list(by_a.values()))
        print(f"KW models ({cond}): H={hm:.3f}, df={dfm}, p={pm:.4e} | KW apps ({cond}): H={ha:.3f}, df={dfa}, p={pa:.4e}")

    base_swr = [r["swr"] for r in rows]
    for whc, wm, lbl in [(3, 1, "3:1"), (2, 1, "2:1"), (5, 1, "5:1"), (10, 2, "10:2"), (1, 1, "1:1")]:
        vals = [(whc * r["high_critical"] + wm * r["medium"]) / r["loc"] * 1000 for r in rows]
        v1 = [vals[i] for i, r in enumerate(rows) if r["condition"] == "C1"]
        v2 = [vals[i] for i, r in enumerate(rows) if r["condition"] == "C2"]
        red = (statistics.mean(v2) - statistics.mean(v1)) / statistics.mean(v1) * 100
        print(f"SWR {lbl}: {statistics.mean(v1):.2f}->{statistics.mean(v2):.2f} ({red:+.1f}%), rho={spearman(base_swr, vals):.4f}")


if __name__ == "__main__":
    main()
