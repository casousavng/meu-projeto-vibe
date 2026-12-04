# Empirical Risk Assessment of AI-Generated DevSecOps Artifacts Across Cloud-Native Layers and Kubernetes Edge

Replication package and Elsevier (`elsarticle`) manuscript prepared for **Information and Software Technology** (single-anonymized review).

**Authors:**
- Carlos Sousa (ISPGaya) — ORCID [0009-0009-9044-0555](https://orcid.org/0009-0009-9044-0555)
- Fernando Almeida (ISPGaya / INESC TEC) — ORCID [0000-0002-6758-4843](https://orcid.org/0000-0002-6758-4843)

## Repository Structure

- `paper/` — Elsevier LaTeX manuscript (`elsarticle`):
  - `article.tex` — Main manuscript (frontmatter, ORCIDs, CRediT, Competing Interest, Funding, GenAI declaration, Data availability, BibTeX)
  - `references.bib` — Verified BibTeX bibliography (38 entries)
  - `highlights.txt` — 5 submission highlights ($\le 85$ characters each)
  - `supplementary.tex` — Supplementary manifests, `NetworkPolicy`, and validation commands
  - `figures/` — `networkpolicy-architecture_en.png`, `multi_llm_sod.png`, `edge_latency_overhead.png`
  - `Makefile` — Build targets (`make`, `make release`, `make clean`; supports `tectonic`, `latexmk`, or `pdflatex`)
- `experiment/` — Multi-LLM static matrix & Raspberry Pi 400 edge benchmarks:
  - `specs/apps.json` — Verbatim C1/C2 prompt templates and 3 application specs (`app-crud`, `app-auth`, `app-orders`)
  - `runs/` — 216 generation attempts (204 valid runs) across 9 LLMs with Trivy `v0.76.2` and Semgrep `v1.187.0` JSON reports
  - `results/multi_llm_findings.csv` — Aggregated per-run static findings
  - `results/edge_benchmark.csv` & `results/multitier_benchmark.csv` — Sequential A/B runtime benchmarks ($N=30$ runs/condition)
  - `results/edge_benchmark_interleaved.csv` & `results/multitier_benchmark_interleaved.csv` — Warmed-up randomized interleaved runtime benchmarks ($N=30$ pairs/topology) with `/proc/stat`, `/proc/meminfo`, and `vcgencmd` telemetry
  - `results/cilium_feasibility_rpi400.txt` — Empirical Cilium `v1.20.3` / Envoy `v1.38.6` eBPF L7 diagnostic on stock `CONFIG_ARM64_VA_BITS=39` Raspberry Pi kernel
  - `multi-tier/` — Controlled three-tier reference topology (`orders-api` $\to$ `inventory-api` $\to$ `postgres-db`) and `cilium-l7-policy.yaml`
  - `scripts/` — `generate_matrix.py`, `scan_artifacts.sh`, `aggregate_scans.py`, `analyze_stats.py`, `analyze_stats_extended.py`, `benchmark_edge.sh`, `benchmark_edge_interleaved.py`, `benchmark_cilium_l7.sh`, `plot_figures.py`
- `meu-projeto-vibe/` — Baseline GitHub Copilot prototype (FastAPI + PostgreSQL + Kubernetes manifests)
- `releases/` — Compiled `article.pdf` and `supplementary.pdf`
- `CITATION.cff` & `.zenodo.json` — Citation and 1-click Zenodo archival metadata

## Build & Reproduction

```bash
# Recompute unified unrounded statistics
python3 experiment/scripts/analyze_stats_extended.py

# Regenerate figures
uv run --with matplotlib python3 experiment/scripts/plot_figures.py

# Compile manuscript & sync releases/
cd paper && make release
```
