# Exploratory Risk Assessment of AI-Generated DevSecOps Artifacts on Kubernetes Edge

Workspace organizado para revisão e submissão na revista **Information and Software Technology** (Elsevier, formato `elsarticle`, limite 15.000 palavras).

## Estrutura

- `paper/` — Manuscrito Elsevier (`elsarticle`):
  - `article.tex` — Manuscrito principal (com frontmatter, CRediT, Data availability e BibTeX)
  - `references.bib` — Base bibliográfica BibTeX (38 entradas)
  - `highlights.txt` — 5 *highlights* de submissão ($\le 85$ caracteres cada)
  - `supplementary.tex` — Material suplementar (manifestos, NetworkPolicy e comandos)
  - `figures/` — Diagramas (`networkpolicy-architecture_en.png`)
  - `Makefile` — Compilação LaTeX + BibTeX (`make`, `make release`, `make clean`)
- `experiment/` — Protocolo expandido para revisão IST:
  - `PROTOCOL.md` — Desenho multi-LLM, multi-app, $N \ge 5$ gerações, $N = 30$ benchmarks
  - `scripts/scan_artifacts.sh` — Análise estática multi-ferramenta (`Trivy` + `Semgrep` + `Checkov`)
  - `scripts/benchmark_edge.sh` — Benchmark repetido ($N=30$) no Raspberry Pi 400
  - `scripts/analyze_stats.py` — Estatística descritiva, Mann-Whitney U / Wilcoxon e Cliff's delta
- `meu-projeto-vibe/` — Baseline v1 da experiência (FastAPI + PostgreSQL + K8s)
- `releases/` — PDFs compilados de referência (`manuscript_baseline.pdf`)
- `references/` — PDFs da literatura de suporte
- `docs/` — Guias de replicação do laboratório e notas de revisão

## Compilação LaTeX

- **Overleaf:** Carregar `paper/` mantendo `figures/` e `references.bib`.
- **Local (macOS):** Instalar MacTeX ou BasicTeX (`brew install --cask basictex`) e executar:
  ```bash
  cd paper && make release
  ```
