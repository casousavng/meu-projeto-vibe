#!/usr/bin/env python3
"""Generate publication-grade figures for the IST manuscript from experiment CSVs."""

import csv
import statistics
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt


def plot_multi_llm_sod(csv_path: str, out_path: str) -> None:
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8")))
    by_mc = defaultdict(list)
    for r in rows:
        by_mc[(r["model"], r["condition"])].append(float(r["sod"]))

    model_order = [
        ("openai/gpt-5.6-luna", "GPT-5.6-Luna"),
        ("anthropic/claude-haiku-5.5", "Claude-Haiku-5.5"),
        ("gemini-4-hydrogen", "Gemini-4-Hydrogen"),
        ("openai/gpt-oss-120b", "GPT-OSS-120B"),
        ("openai/gpt-oss-20b", "GPT-OSS-20B"),
        ("qwen/qwen3.8-27b", "Qwen3.8-27B*"),
        ("nvidia/nemotron-3-ultra-550b-a55b:free", "Nemotron-550B"),
        ("baidu/ernie-5.5-flash-preview:free", "ERNIE-5.5-Flash"),
        ("particle-ai/particle-1:free", "Particle-1"),
    ]

    labels, c1_means, c1_sds, c2_means, c2_sds = [], [], [], [], []
    for key, short in model_order:
        v1 = by_mc[(key, "C1")]
        v2 = by_mc[(key, "C2")]
        labels.append(short)
        c1_means.append(statistics.mean(v1))
        c1_sds.append(statistics.stdev(v1) if len(v1) > 1 else 0.0)
        c2_means.append(statistics.mean(v2))
        c2_sds.append(statistics.stdev(v2) if len(v2) > 1 else 0.0)

    x = list(range(len(labels)))
    w = 0.36
    fig, ax = plt.subplots(figsize=(10.5, 4.4), dpi=300)
    b1 = ax.bar([i - w / 2 for i in x], c1_means, w, yerr=c1_sds, capsize=3,
                label="C1: Zero-Shot", color="#c0392b", alpha=0.88, error_kw={"lw": 0.9})
    b2 = ax.bar([i + w / 2 for i in x], c2_means, w, yerr=c2_sds, capsize=3,
                label="C2: Security-Guided", color="#2980b9", alpha=0.88, error_kw={"lw": 0.9})

    ax.set_ylabel("Security Occurrence Density (occ./kLoC)", fontsize=10)
    ax.set_title("Security Occurrence Density (SOD) by LLM and Prompt Condition (N = 204 Valid Runs)", fontsize=11, pad=10)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=22, ha="right", fontsize=9)
    ax.set_ylim(0, max(m + s for m, s in zip(c1_means, c1_sds)) * 1.15)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(frameon=True, fontsize=9, loc="upper right")

    for rect, val in zip(b1, c1_means):
        ax.text(rect.get_x() + rect.get_width() / 2, val + 1.5, f"{val:.1f}", ha="center", va="bottom", fontsize=7.5)
    for rect, val in zip(b2, c2_means):
        ax.text(rect.get_x() + rect.get_width() / 2, val + 1.5, f"{val:.1f}", ha="center", va="bottom", fontsize=7.5)

    fig.text(0.01, 0.01, "*Qwen3.8-27B: 12/15 C2 attempts failed via <tool_call> hallucination (n=3 valid C2 runs).", fontsize=7.5, color="#555555")
    plt.tight_layout(rect=[0, 0.04, 1, 1])
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_edge_latency(single_csv: str, multi_csv: str, out_path: str) -> None:
    s_rows = list(csv.DictReader(open(single_csv, encoding="utf-8")))
    m_rows = list(csv.DictReader(open(multi_csv, encoding="utf-8")))

    e1 = [float(r["avg_latency_ms"]) for r in s_rows if r["condition"] == "E1_flat"]
    e2 = [float(r["avg_latency_ms"]) for r in s_rows if r["condition"] == "E2_netpol"]
    m1 = [float(r["avg_latency_ms"]) for r in m_rows if r["condition"] == "M1_flat"]
    m2 = [float(r["avg_latency_ms"]) for r in m_rows if r["condition"] == "M2_netpol"]

    fig, axes = plt.subplots(1, 2, figsize=(8.8, 3.8), dpi=300)

    bp1 = axes[0].boxplot([e1, e2], tick_labels=["E1: Flat", "E2: NetworkPolicy"], patch_artist=True, widths=0.45)
    for patch, col in zip(bp1["boxes"], ["#e67e22", "#27ae60"]):
        patch.set_facecolor(col)
        patch.set_alpha(0.75)
    axes[0].set_title("Single-Tier (API -> PG, +1.06%)", fontsize=10)
    axes[0].set_ylabel("Average Latency (ms)", fontsize=9.5)
    axes[0].grid(axis="y", linestyle="--", alpha=0.35)

    bp2 = axes[1].boxplot([m1, m2], tick_labels=["M1: Flat", "M2: NetworkPolicy"], patch_artist=True, widths=0.45)
    for patch, col in zip(bp2["boxes"], ["#e67e22", "#27ae60"]):
        patch.set_facecolor(col)
        patch.set_alpha(0.75)
    axes[1].set_title("Three-Tier (Orders -> Inv. -> PG, +1.05%)", fontsize=10)
    axes[1].set_ylabel("Average Latency (ms)", fontsize=9.5)
    axes[1].grid(axis="y", linestyle="--", alpha=0.35)

    fig.suptitle("Edge NetworkPolicy Latency Overhead on Raspberry Pi 400 (N = 30 Runs per Condition)", fontsize=11, y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.93])
    plt.savefig(out_path, dpi=300)
    plt.close(fig)


if __name__ == "__main__":
    plot_multi_llm_sod("experiment/results/multi_llm_findings.csv", "paper/figures/multi_llm_sod.png")
    plot_edge_latency(
        "experiment/results/edge_benchmark.csv",
        "experiment/results/multitier_benchmark.csv",
        "paper/figures/edge_latency_overhead.png",
    )
    print("Generated both figures successfully.")
