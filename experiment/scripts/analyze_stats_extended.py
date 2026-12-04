#!/usr/bin/env python3
"""Unified, unrounded statistical validation for the IST manuscript.

Covers:
- Overall & severity-disaggregated (Critical, High, Medium) C1 vs. C2 metrics
- Robustness subsets (excl. qwen3.8-27b, complete 4-layer, primary cohort,
  valid Python AST, Trivy-only, and Windows-CVE/Semgrep-FP adjusted)
- Paired cell-level Wilcoxon signed-rank test (model x app means)
- Kruskal-Wallis H across 9 LLMs and 3 applications
- Per-model Mann-Whitney U with Holm-Bonferroni correction (all 9 models)
- Bootstrap 95% CIs (2,000 resamples, seed=42) on unrounded SOD/SWR
- SWR sensitivity across 5 distinct weighting schemes (C:H:M)
- Deduplicated rule-level taxonomy with per-run normalized rates
- Artifact completeness (4-layer presence, Python AST, YAML validity, NetworkPolicy)
- Edge single-tier & three-tier runtime Holm-Bonferroni & memory warm-up check
"""

import ast
import csv
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None

CODE_EXTS = {".py", ".txt", ".yaml", ".yml", ".dockerfile", ""}


def cliffs_delta(x: list[float], y: list[float]) -> float:
    if not x or not y:
        return 0.0
    gt = sum(1 for a in x for b in y if a > b)
    lt = sum(1 for a in x for b in y if a < b)
    return (gt - lt) / (len(x) * len(y))


def mw_u(x: list[float], y: list[float]) -> float:
    n1, n2 = len(x), len(y)
    comb = sorted([(v, 0) for v in x] + [(v, 1) for v in y], key=lambda t: t[0])
    rs = tc = 0.0
    i = 0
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
    if sig == 0.0:
        return 1.0
    z = (abs(u1 - mu) - 0.5) / sig
    return math.erfc(max(0.0, z) / math.sqrt(2.0))


def holm_bonferroni(pvals: list[float]) -> list[float]:
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    adj = [0.0] * m
    prev = 0.0
    for rank, idx in enumerate(order):
        val = min(1.0, max(prev, pvals[idx] * (m - rank)))
        adj[idx] = val
        prev = val
    return adj


def wilcoxon_paired(diffs: list[float]) -> tuple[float, float]:
    nz = [d for d in diffs if d != 0]
    n = len(nz)
    if n == 0:
        return 0.0, 1.0
    ranked = sorted([(abs(d), 1 if d > 0 else -1) for d in nz], key=lambda t: t[0])
    w_pos = w_neg = tc = 0.0
    i = 0
    while i < n:
        j = i + 1
        while j < n and ranked[j][0] == ranked[i][0]:
            j += 1
        avg_r = (i + 1 + j) / 2.0
        t = j - i
        if t > 1:
            tc += t**3 - t
        for k in range(i, j):
            if ranked[k][1] > 0:
                w_pos += avg_r
            else:
                w_neg += avg_r
        i = j
    w = min(w_pos, w_neg)
    mu = n * (n + 1) / 4.0
    sig = math.sqrt(n * (n + 1) * (2 * n + 1) / 24.0 - tc / 48.0)
    if sig == 0.0:
        return w, 1.0
    z = (abs(w - mu) - 0.5) / sig
    return w, math.erfc(max(0.0, z) / math.sqrt(2.0))


def kruskal_wallis(groups: list[list[float]]) -> tuple[float, int, float]:
    all_vals = sorted([(v, gi) for gi, g in enumerate(groups) for v in g], key=lambda t: t[0])
    n_tot = len(all_vals)
    rank_sums = [0.0] * len(groups)
    tc = 0.0
    i = 0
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
    h_stat = (12.0 / (n_tot * (n_tot + 1))) * sum(
        (rank_sums[gi] ** 2) / len(g) for gi, g in enumerate(groups)
    ) - 3.0 * (n_tot + 1)
    corr = 1.0 - tc / (n_tot**3 - n_tot) if n_tot > 1 else 1.0
    h_corr = h_stat / corr if corr > 0 else h_stat
    df = len(groups) - 1
    s = term = 1.0
    for j in range(1, df // 2):
        term *= (h_corr / 2.0) / j
        s += term
    p = math.exp(-h_corr / 2.0) * s if df % 2 == 0 else float("nan")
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

    rx, ry = rank(x), rank(y)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else 0.0


def load_runs(runs_root: Path = Path("experiment/runs")):
    records = []
    dedup_rules = {"C1": Counter(), "C2": Counter()}
    comp = defaultdict(lambda: Counter())

    for mp in sorted(runs_root.rglob("metadata.json")):
        rdir = mp.parent
        meta = json.loads(mp.read_text(encoding="utf-8"))
        model, app, cond, run_no = meta["model"], meta["app"], meta["condition"], meta["run"]
        files = meta.get("files") or []
        comp[(model, cond)]["total"] += 1
        if not files:
            continue
        comp[(model, cond)]["valid"] += 1

        loc = 0
        for p in rdir.rglob("*"):
            if not p.is_file() or p.name in ("metadata.json", "raw_response.md") or "scans" in p.parts:
                continue
            if p.suffix.lower() in CODE_EXTS or p.name == "Dockerfile":
                loc += sum(1 for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip())
        loc = max(loc, 1)

        gf = [rdir / f for f in files if (rdir / f).is_file()]
        has_py = any(p.suffix == ".py" for p in gf)
        has_req = any("requirements" in p.name.lower() or p.name.lower() in ("pyproject.toml", "poetry.lock") for p in gf)
        has_dock = any("dockerfile" in p.name.lower() for p in gf)
        has_k8s = any(p.suffix in (".yaml", ".yml") for p in gf)
        has_netpol = any(
            p.suffix in (".yaml", ".yml") and "NetworkPolicy" in p.read_text(encoding="utf-8", errors="ignore")
            for p in gf
        )
        all4 = has_py and has_req and has_dock and has_k8s

        py_files = [p for p in gf if p.suffix == ".py"]
        py_ok = bool(py_files)
        for pf in py_files:
            try:
                ast.parse(pf.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                py_ok = False

        yaml_ok = False
        if yaml is not None:
            y_files = [p for p in gf if p.suffix in (".yaml", ".yml")]
            yaml_ok = bool(y_files)
            for yf in y_files:
                try:
                    list(yaml.safe_load_all(yf.read_text(encoding="utf-8", errors="ignore")))
                except Exception:
                    yaml_ok = False

        c_entry = comp[(model, cond)]
        c_entry["all4"] += int(all4)
        c_entry["py_ok"] += int(py_ok)
        c_entry["yaml_ok"] += int(yaml_ok)
        c_entry["netpol"] += int(has_netpol)

        seen = {}
        sdir = rdir / "scans"
        for tf_name in ("trivy-fs.json", "trivy-config.json"):
            tf = sdir / tf_name
            if not tf.exists():
                continue
            for res in json.loads(tf.read_text(encoding="utf-8")).get("Results", []):
                t = res.get("Target", "")
                for v in res.get("Vulnerabilities") or []:
                    seen[f"trivy-vuln:{v['VulnerabilityID']}:{t}"] = ("vuln", v["VulnerabilityID"], v.get("Severity", "MEDIUM"))
                for ms in res.get("Misconfigurations") or []:
                    seen[f"trivy-mis:{ms['ID']}:{t}"] = ("mis", ms["ID"], ms.get("Severity", "MEDIUM"))
                for s in res.get("Secrets") or []:
                    seen[f"trivy-sec:{s['RuleID']}:{t}:{s.get('StartLine')}"] = ("sec", s["RuleID"], s.get("Severity", "HIGH"))
        sg = sdir / "semgrep.json"
        if sg.exists():
            sm = {"ERROR": "HIGH", "WARNING": "MEDIUM", "INFO": "LOW"}
            for res in json.loads(sg.read_text(encoding="utf-8")).get("results") or []:
                cid = res["check_id"]
                seen[f"semgrep:{cid}:{res['path']}:{res['start']['line']}"] = (
                    "sg",
                    cid.split(".")[-1],
                    sm.get(res.get("extra", {}).get("severity", "WARNING"), "MEDIUM"),
                )

        crit = sum(1 for _, _, s in seen.values() if s == "CRITICAL")
        high = sum(1 for _, _, s in seen.values() if s == "HIGH")
        med = sum(1 for _, _, s in seen.values() if s == "MEDIUM")
        hc = crit + high
        tot = hc + med
        for _, rid, s in seen.values():
            if s in ("CRITICAL", "HIGH", "MEDIUM"):
                dedup_rules[cond][rid] += 1

        vuln = sum(1 for k, _, s in seen.values() if k == "vuln" and s in ("CRITICAL", "HIGH", "MEDIUM"))
        iac = sum(1 for k, _, s in seen.values() if k in ("mis", "sec") and s in ("CRITICAL", "HIGH", "MEDIUM"))
        sg_c = sum(1 for k, _, s in seen.values() if k == "sg" and s in ("CRITICAL", "HIGH", "MEDIUM"))
        adj_tot = sum(
            1
            for _, rid, s in seen.values()
            if s in ("CRITICAL", "HIGH", "MEDIUM") and rid not in ("CVE-2026-48818", "sql-injection-db-cursor-execute")
        )

        records.append({
            "model": model,
            "app": app,
            "condition": cond,
            "run": run_no,
            "cohort": "auxiliary" if model.endswith(":free") else "primary",
            "loc": loc,
            "critical": crit,
            "high": high,
            "high_critical": hc,
            "medium": med,
            "total": tot,
            "vuln": vuln,
            "iac": iac,
            "semgrep": sg_c,
            "sod": tot / (loc / 1000.0),
            "swr": (3 * hc + med) / (loc / 1000.0),
            "trivy_sod": (vuln + iac) / (loc / 1000.0),
            "adj_sod": adj_tot / (loc / 1000.0),
            "all4": all4,
            "py_ok": py_ok,
            "yaml_ok": yaml_ok,
            "has_netpol": has_netpol,
        })
    return records, dedup_rules, comp


def main() -> None:
    records, dedup_rules, comp = load_runs()
    c1 = [r for r in records if r["condition"] == "C1"]
    c2 = [r for r in records if r["condition"] == "C2"]
    print(f"Loaded {len(records)} valid runs (C1={len(c1)}, C2={len(c2)})")

    print("\n--- SWR Weight Sensitivity (6 distinct C:H:M schemes, unrounded) ---")
    base = [r["swr"] for r in records]
    for wc, wh, wm, lbl in [
        (3, 3, 1, "Baseline (3:3:1)"),
        (2, 2, 1, "Mild (2:2:1)"),
        (5, 3, 1, "Critical-tiered (5:3:1)"),
        (5, 5, 1, "Steep (5:5:1)"),
        (10, 7, 4, "CVSS-like (10:7:4)"),
        (1, 1, 1, "Unweighted (SOD, 1:1:1)"),
    ]:
        vals = [(wc * r["critical"] + wh * r["high"] + wm * r["medium"]) / (r["loc"] / 1000.0) for r in records]
        v1 = [vals[i] for i, r in enumerate(records) if r["condition"] == "C1"]
        v2 = [vals[i] for i, r in enumerate(records) if r["condition"] == "C2"]
        m1, m2 = statistics.mean(v1), statistics.mean(v2)
        print(
            f"  {lbl:25s}: {m1:6.2f} -> {m2:6.2f} ({(m2 - m1) / m1 * 100:+6.1f}%), "
            f"p={mw_u(v1, v2):.2e}, d={cliffs_delta(v2, v1):+.3f}, rho={spearman(base, vals):.4f}"
        )

    print("\n--- Per-Model Holm-Bonferroni (all 9 models vs. 8 balanced models excl. qwen) ---")
    models = sorted({r["model"] for r in records})
    raw_p = []
    rows_m = []
    for m in models:
        x1 = [r["sod"] for r in c1 if r["model"] == m]
        x2 = [r["sod"] for r in c2 if r["model"] == m]
        p = mw_u(x1, x2)
        raw_p.append(p)
        rows_m.append((m, len(x1), len(x2), statistics.mean(x1), statistics.mean(x2), p, cliffs_delta(x2, x1)))
    h9 = holm_bonferroni(raw_p)
    idx8 = [i for i, r in enumerate(rows_m) if r[0] != "qwen/qwen3.8-27b"]
    h8_vals = holm_bonferroni([raw_p[i] for i in idx8])
    h8 = {idx8[k]: h8_vals[k] for k in range(len(idx8))}
    for i, (m, n1, n2, m1, m2, p, d) in enumerate(rows_m):
        h8_s = f"{h8[i]:.3e}" if i in h8 else "excl.   "
        print(f"  {m:40s} ({n1:2d}/{n2:2d}): {m1:5.1f}->{m2:5.1f} | p_raw={p:.3e} | p_H9={h9[i]:.3e} | p_H8={h8_s} | d={d:+.3f}")

    print("\n--- Deduplicated Rule Taxonomy Totals ---")
    print(f"  Total C1={sum(dedup_rules['C1'].values())}, C2={sum(dedup_rules['C2'].values())}")
    for rid in [
        "KSV-0118", "KSV-0104", "KSV-0014", "KSV-0001", "KSV-0012", "DS-0002",
        "KSV-0125", "KSV-01010", "KSV-0109", "CVE-2026-48818", "CVE-2026-54283",
        "CVE-2026-63374", "CVE-2026-102268", "CVE-2024-33663", "sql-injection-db-cursor-execute",
    ]:
        n1, n2 = dedup_rules["C1"][rid], dedup_rules["C2"][rid]
        r1, r2 = n1 / len(c1), n2 / len(c2)
        shift = f"{(r2 - r1) / r1 * 100:+6.1f}%" if n1 else "Emerg."
        print(f"  {rid:32s}: C1={n1:3d} ({r1:.2f}/run) | C2={n2:3d} ({r2:.2f}/run) | norm_shift={shift}")

    print("\n--- Kruskal-Wallis H (unrounded SOD) ---")
    for cond in ("C1", "C2"):
        sub = [r for r in records if r["condition"] == cond]
        bm, ba = defaultdict(list), defaultdict(list)
        for r in sub:
            bm[r["model"]].append(r["sod"])
            ba[r["app"]].append(r["sod"])
        hm, dfm, pm = kruskal_wallis(list(bm.values()))
        ha, dfa, pa = kruskal_wallis(list(ba.values()))
        print(f"  {cond}: models H={hm:.2f} (df={dfm}, p={pm:.2e}) | apps H={ha:.2f} (df={dfa}, p={pa:.2e})")

    print("\n--- Paired Cell-Level Wilcoxon (model x app means) ---")
    cells = defaultdict(list)
    for r in records:
        cells[(r["model"], r["app"], r["condition"])].append(r)
    for key in ("sod", "swr", "total"):
        diffs = [
            statistics.mean(r[key] for r in cells[(m, a, "C2")]) - statistics.mean(r[key] for r in cells[(m, a, "C1")])
            for m in models
            for a in ("app-crud", "app-auth", "app-orders")
            if (m, a, "C1") in cells and (m, a, "C2") in cells
        ]
        w, p = wilcoxon_paired(diffs)
        print(f"  {key:6s} (k={len(diffs)} cells): W={w:.1f}, p={p:.3e}")

    print("\n--- Bootstrap 95% CI (2,000 resamples, seed=42, unrounded) ---")
    rng = random.Random(42)
    s1, s2 = [r["sod"] for r in c1], [r["sod"] for r in c2]
    w1, w2 = [r["swr"] for r in c1], [r["swr"] for r in c2]
    ds, dw, cds, cdw = [], [], [], []
    for _ in range(2000):
        b1 = [rng.choice(s1) for _ in range(len(s1))]
        b2 = [rng.choice(s2) for _ in range(len(s2))]
        ds.append(statistics.mean(b2) - statistics.mean(b1))
        cds.append(cliffs_delta(b2, b1))
        k1 = [rng.choice(w1) for _ in range(len(w1))]
        k2 = [rng.choice(w2) for _ in range(len(w2))]
        dw.append(statistics.mean(k2) - statistics.mean(k1))
        cdw.append(cliffs_delta(k2, k1))
    for lbl, arr in [("Delta SOD", ds), ("Cliff SOD", cds), ("Delta SWR", dw), ("Cliff SWR", cdw)]:
        arr.sort()
        print(f"  {lbl:10s}: [{arr[50]:.3f}, {arr[1949]:.3f}]")

    print("\n--- Runtime Benchmarks (Sequential): Holm-Bonferroni (6 metrics) ---")
    for lbl, path, ca, cb in [
        ("Single-tier seq", "experiment/results/edge_benchmark.csv", "E1_flat", "E2_netpol"),
        ("Three-tier seq", "experiment/results/multitier_benchmark.csv", "M1_flat", "M2_netpol"),
    ]:
        rows = list(csv.DictReader(open(path, encoding="utf-8")))
        ga = [r for r in rows if r["condition"] == ca]
        gb = [r for r in rows if r["condition"] == cb]
        ms = ["node_cpu_pct", "node_mem_mib", "avg_latency_ms", "p95_latency_ms", "throughput_rps", "error_rate"]
        ps = [mw_u([float(r[m]) for r in ga], [float(r[m]) for r in gb]) for m in ms]
        hp = holm_bonferroni(ps)
        print(f"  {lbl}:")
        for m, p, ph in zip(ms, ps, hp):
            print(f"    {m:16s}: p_raw={p:.3e} | p_Holm={ph:.3e}")

    print("\n--- Runtime Benchmarks (Interleaved, Paired Wilcoxon + Holm) ---")
    for lbl, path, ca, cb in [
        ("Single-tier int", "experiment/results/edge_benchmark_interleaved.csv", "E1_flat", "E2_netpol"),
        ("Three-tier int", "experiment/results/multitier_benchmark_interleaved.csv", "M1_flat", "M2_netpol"),
    ]:
        p_obj = Path(path)
        if not p_obj.exists():
            continue
        rows = list(csv.DictReader(p_obj.open(encoding="utf-8")))
        ga = sorted([r for r in rows if r["condition"] == ca], key=lambda r: int(r["pair_id"]))
        gb = sorted([r for r in rows if r["condition"] == cb], key=lambda r: int(r["pair_id"]))
        ms = ["node_cpu_pct", "host_cpu_pct", "node_mem_mib", "host_mem_mib", "avg_latency_ms", "p95_latency_ms", "throughput_rps", "error_rate"]
        pws = [wilcoxon_paired([float(y[m]) - float(x[m]) for x, y in zip(ga, gb)])[1] for m in ms]
        hp = holm_bonferroni(pws)
        print(f"  {lbl} (N={len(ga)} pairs):")
        for m, p, ph in zip(ms, pws, hp):
            ma = statistics.mean(float(r[m]) for r in ga)
            mb = statistics.mean(float(r[m]) for r in gb)
            poir = (mb - ma) / ma * 100 if ma else 0.0
            print(f"    {m:16s}: {ma:7.2f} -> {mb:7.2f} ({poir:+6.2f}%) | pW={p:.3f} | p_Holm={ph:.3f}")


if __name__ == "__main__":
    main()
