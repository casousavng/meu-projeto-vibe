#!/usr/bin/env python3
"""Aggregate multi-tool scan reports (Trivy, Semgrep, Checkov) across all runs into CSV."""

import argparse
import csv
import json
from pathlib import Path

CODE_EXTS = {".py", ".txt", ".yaml", ".yml", ".dockerfile", ""}


def count_loc(run_dir: Path) -> int:
    total = 0
    for p in run_dir.rglob("*"):
        if not p.is_file() or p.name in ("metadata.json", "raw_response.md"):
            continue
        if "scans" in p.parts:
            continue
        if p.suffix.lower() in CODE_EXTS or p.name == "Dockerfile":
            lines = [ln for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            total += len(lines)
    return total


def parse_trivy(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    items = []
    for res in data.get("Results", []):
        target = res.get("Target", "")
        for v in res.get("Vulnerabilities", []):
            items.append((f"trivy-vuln:{v.get('VulnerabilityID')}:{target}", v.get("Severity", "MEDIUM")))
        for m in res.get("Misconfigurations", []):
            items.append((f"trivy-mis:{m.get('ID')}:{target}", m.get("Severity", "MEDIUM")))
        for s in res.get("Secrets", []):
            items.append((f"trivy-sec:{s.get('RuleID')}:{target}:{s.get('StartLine')}", s.get("Severity", "HIGH")))
    return items


def parse_semgrep(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    sev_map = {"ERROR": "HIGH", "WARNING": "MEDIUM", "INFO": "LOW"}
    items = []
    for res in data.get("results", []):
        sev = sev_map.get(res.get("extra", {}).get("severity", "WARNING"), "MEDIUM")
        items.append((f"semgrep:{res.get('check_id')}:{res.get('path')}:{res.get('start', {}).get('line')}", sev))
    return items


def main() -> None:
    parser = argparse.ArgumentParser(description="Aggregate static scan findings into CSV.")
    parser.add_argument("--runs-root", default="experiment/runs")
    parser.add_argument("--out-csv", default="experiment/results/multi_llm_findings.csv")
    args = parser.parse_args()

    rows = []
    for meta_path in sorted(Path(args.runs_root).rglob("metadata.json")):
        run_dir = meta_path.parent
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not meta.get("files"):
            continue
        scan_dir = run_dir / "scans"

        raw_findings = (
            parse_trivy(scan_dir / "trivy-fs.json")
            + parse_trivy(scan_dir / "trivy-config.json")
            + parse_semgrep(scan_dir / "semgrep.json")
        )
        dedup = dict(raw_findings)
        high_cnt = sum(1 for s in dedup.values() if s in ("CRITICAL", "HIGH"))
        med_cnt = sum(1 for s in dedup.values() if s == "MEDIUM")
        total = high_cnt + med_cnt
        loc = max(count_loc(run_dir), 1)
        sod = round(total / (loc / 1000.0), 2)
        swr = round((3 * high_cnt + med_cnt) / (loc / 1000.0), 2)

        rows.append({
            "model": meta["model"],
            "app": meta["app"],
            "condition": meta["condition"],
            "run": meta["run"],
            "loc": loc,
            "high_critical": high_cnt,
            "medium": med_cnt,
            "total_findings": total,
            "sod": sod,
            "swr": swr,
        })

    out = Path(args.out_csv)
    out.parent.mkdir(parents=True, exist_ok=True)
    if rows:
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    print(f"Aggregated {len(rows)} runs -> {out}")


if __name__ == "__main__":
    main()
