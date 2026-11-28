#!/usr/bin/env python3
"""Statistical analysis for repeated edge benchmarks and multi-run static findings.

Computes Mean, SD, Median, IQR, Mann-Whitney U / Wilcoxon signed-rank p-values,
and Cliff's delta effect size between two experimental conditions.
"""

import argparse
import csv
import math
import statistics
from collections import defaultdict


def load_csv(path: str, group_col: str) -> dict[str, list[dict[str, float]]]:
    groups: dict[str, list[dict[str, float]]] = defaultdict(list)
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            label = row[group_col]
            parsed = {}
            for k, v in row.items():
                if k in (group_col, "run"):
                    continue
                try:
                    parsed[k] = float(v)
                except ValueError:
                    pass
            groups[label].append(parsed)
    return groups


def cliffs_delta(x: list[float], y: list[float]) -> float:
    """Compute Cliff's delta effect size in [-1, 1]."""
    if not x or not y:
        return 0.0
    gt = sum(1 for a in x for b in y if a > b)
    lt = sum(1 for a in x for b in y if a < b)
    return (gt - lt) / (len(x) * len(y))


def mann_whitney_p(x: list[float], y: list[float]) -> float:
    """Asymptotic two-sided Mann-Whitney U p-value with tie correction."""
    n1, n2 = len(x), len(y)
    combined = sorted([(v, 0) for v in x] + [(v, 1) for v in y], key=lambda t: t[0])
    ranks_sum_x = 0.0
    tie_corr = 0.0
    i = 0
    while i < len(combined):
        j = i + 1
        while j < len(combined) and combined[j][0] == combined[i][0]:
            j += 1
        avg_rank = (i + 1 + j) / 2.0
        t = j - i
        if t > 1:
            tie_corr += t**3 - t
        for k in range(i, j):
            if combined[k][1] == 0:
                ranks_sum_x += avg_rank
        i = j
    u1 = ranks_sum_x - n1 * (n1 + 1) / 2.0
    mu = n1 * n2 / 2.0
    n = n1 + n2
    sigma = math.sqrt((n1 * n2 / 12.0) * ((n + 1) - tie_corr / (n * (n - 1)))) if n > 1 else 0.0
    if sigma == 0.0:
        return 1.0
    z = (abs(u1 - mu) - 0.5) / sigma
    return math.erfc(max(0.0, z) / math.sqrt(2.0))


def summarize(vals: list[float]) -> tuple[float, float, float, float]:
    mean = statistics.mean(vals)
    sd = statistics.stdev(vals) if len(vals) > 1 else 0.0
    med = statistics.median(vals)
    q = statistics.quantiles(vals, n=4) if len(vals) >= 4 else [med, med, med]
    iqr = q[2] - q[0]
    return mean, sd, med, iqr


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare two conditions from CSV metrics.")
    parser.add_argument("csv_path", help="Input CSV file")
    parser.add_argument("cond_a", help="Baseline condition label")
    parser.add_argument("cond_b", help="Comparison condition label")
    parser.add_argument("--group-col", default="condition", help="Grouping column name")
    parser.add_argument("--paired", action="store_true", help="Use Wilcoxon signed-rank test")
    args = parser.parse_args()

    try:
        from scipy import stats  # type: ignore
    except ImportError:
        stats = None

    groups = load_csv(args.csv_path, args.group_col)
    if args.cond_a not in groups or args.cond_b not in groups:
        raise SystemExit(f"Conditions not found. Available: {list(groups.keys())}")

    metrics = list(groups[args.cond_a][0].keys())
    print(f"{'Metric':<20} | {args.cond_a + ' (Mean±SD)':<22} | {args.cond_b + ' (Mean±SD)':<22} | {'p-value':<10} | {'Cliff d':<8}")
    print("-" * 92)

    for m in metrics:
        xa = [r[m] for r in groups[args.cond_a] if m in r]
        xb = [r[m] for r in groups[args.cond_b] if m in r]
        ma, sda, _, _ = summarize(xa)
        mb, sdb, _, _ = summarize(xb)
        d = cliffs_delta(xb, xa)

        p_str = "n/a"
        if len(xa) >= 3 and len(xb) >= 3:
            if stats is not None:
                if args.paired and len(xa) == len(xb):
                    _, p = stats.wilcoxon(xa, xb)
                else:
                    _, p = stats.mannwhitneyu(xa, xb, alternative="two-sided")
            else:
                p = mann_whitney_p(xa, xb)
            p_str = f"{p:.4g}" if not math.isnan(p) else "n/a"

        print(f"{m:<20} | {ma:>9.3f} ± {sda:<9.3f} | {mb:>9.3f} ± {sdb:<9.3f} | {p_str:<10} | {d:>+7.3f}")


if __name__ == "__main__":
    main()
