#!/usr/bin/env python3
"""Generate publication-grade figures for the IST manuscript.

Produces:
1. paper/figures/networkpolicy-architecture_en.png (side-by-side C1-A vs. C1-B topology)
2. paper/figures/multi_llm_sod.png (grouped boxplots + jittered points + mean diamonds)
3. paper/figures/edge_latency_overhead.png (boxplots + jittered points with truncated-axis note)
"""

import csv
import random
import statistics
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.lines import Line2D


plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "axes.edgecolor": "#333333",
    "axes.linewidth": 0.8,
})


def plot_topology_c1a_c1b(out_path: str) -> None:
    """Clean side-by-side schematic contrasting C1-A (flat) vs. C1-B (NetworkPolicy)."""
    fig, axes = plt.subplots(1, 2, figsize=(10.6, 3.85), dpi=300)
    fig.patch.set_facecolor("white")

    panels = [
        (axes[0], "A) Condition C1-A: Flat Network (No NetworkPolicy)", False),
        (axes[1], "B) Condition C1-B: Compensatory L3/L4 NetworkPolicy", True),
    ]

    for ax, title, has_policy in panels:
        ax.set_xlim(0, 10)
        ax.set_ylim(0, 6.2)
        ax.axis("off")

        # Cluster boundary
        cluster = patches.Rectangle(
            (0.25, 0.55), 9.5, 4.85,
            linewidth=1.1, edgecolor="#374151", facecolor="#F8FAFC", linestyle="-"
        )
        ax.add_patch(cluster)
        ax.text(
            0.45, 5.13,
            "k3d / k3s Cluster — Raspberry Pi 400 (Flannel + embedded kube-router)",
            fontsize=7.3, fontweight="bold", color="#1F2937", va="center",
        )
        ax.set_title(title, fontsize=9.8, fontweight="bold", color="#111827", pad=8)

        # hacker-pod
        hacker = patches.Rectangle(
            (0.65, 1.35), 2.15, 1.35,
            linewidth=1.2, edgecolor="#991B1B", facecolor="#FEE2E2"
        )
        ax.add_patch(hacker)
        ax.text(1.725, 2.20, "hacker-pod", fontsize=8.6, fontweight="bold", color="#7F1D1D", ha="center", va="center")
        ax.text(1.725, 1.72, "unauthorized pod\n(busybox / nc)", fontsize=6.9, color="#7F1D1D", ha="center", va="center")

        # api-vibe
        api = patches.Rectangle(
            (3.75, 3.20), 2.15, 1.35,
            linewidth=1.2, edgecolor="#1E40AF", facecolor="#DBEAFE"
        )
        ax.add_patch(api)
        ax.text(4.825, 4.08, "api-vibe", fontsize=8.6, fontweight="bold", color="#1E3A8A", ha="center", va="center")
        ax.text(4.825, 3.60, "FastAPI :8000\napp=api-vibe", fontsize=6.9, color="#1E3A8A", ha="center", va="center")

        # postgres-db
        db = patches.Rectangle(
            (7.30, 1.95), 2.10, 1.60,
            linewidth=1.2, edgecolor="#065F46", facecolor="#D1FAE5"
        )
        ax.add_patch(db)
        ax.text(8.35, 3.05, "postgres-db", fontsize=8.6, fontweight="bold", color="#064E3B", ha="center", va="center")
        ax.text(8.35, 2.50, "PostgreSQL :5432\napp=postgres-db", fontsize=6.9, color="#064E3B", ha="center", va="center")

        # hacker-pod -> api-vibe (allowed in both; outside DB policy scope)
        ax.annotate(
            "", xy=(3.72, 3.78), xytext=(1.95, 2.73),
            arrowprops=dict(arrowstyle="-|>", lw=1.1, color="#6B7280", ls="--"),
        )
        ax.text(
            2.15, 3.62, "TCP/8000\n(outside DB scope)",
            fontsize=6.5, color="#4B5563", ha="center", va="center",
            bbox=dict(boxstyle="square,pad=0.15", fc="#F8FAFC", ec="none"),
        )

        # api-vibe -> postgres-db (legitimate allowed flow)
        ax.annotate(
            "", xy=(7.26, 3.05), xytext=(5.93, 3.72),
            arrowprops=dict(arrowstyle="-|>", lw=1.5, color="#047857"),
        )
        if has_policy:
            ax.text(
                6.36, 2.82, "TCP/5432\nallowed",
                fontsize=6.2, fontweight="bold", color="#065F46", ha="center", va="center",
            )
        else:
            ax.text(
                6.58, 3.84, "TCP/5432\nallowed",
                fontsize=6.5, fontweight="bold", color="#065F46", ha="center", va="center",
            )

        if not has_policy:
            # Direct lateral access ALLOWED in C1-A
            ax.annotate(
                "", xy=(7.26, 2.25), xytext=(2.83, 1.95),
                arrowprops=dict(arrowstyle="-|>", lw=1.7, color="#B91C1C"),
            )
            ax.text(
                5.15, 1.56, "TCP/5432 REACHABLE (lateral bypass)",
                fontsize=6.7, fontweight="bold", color="#991B1B", ha="center", va="center",
                bbox=dict(boxstyle="square,pad=0.18", fc="#FEE2E2", ec="#DC2626", lw=0.6),
            )
            ax.text(
                5.0, 0.88, "Static flaws: 14  |  BRR = 0% (1/1 DB reachable)",
                fontsize=7.1, color="#374151", ha="center", va="center",
            )
        else:
            # NetworkPolicy barrier shield around postgres-db ingress
            shield = patches.Rectangle(
                (6.92, 1.35), 0.22, 2.55,
                linewidth=1.0, edgecolor="#B45309", facecolor="#FDE68A", hatch="////"
            )
            ax.add_patch(shield)
            ax.text(
                7.28, 4.38, "NetworkPolicy\ndb-allow-api-only",
                fontsize=6.3, fontweight="bold", color="#92400E", ha="center", va="center",
                bbox=dict(boxstyle="square,pad=0.18", fc="#FEF3C7", ec="#D97706", lw=0.7),
            )
            # Blocked arrow stopping at shield
            ax.annotate(
                "", xy=(6.87, 2.02), xytext=(2.83, 1.95),
                arrowprops=dict(arrowstyle="-|>", lw=1.6, color="#B91C1C", ls=":"),
            )
            ax.text(6.72, 2.02, "X", fontsize=10.5, fontweight="bold", color="#B91C1C", ha="center", va="center")
            ax.text(
                4.86, 1.56, "TCP/5432 BLOCKED / timeout",
                fontsize=6.7, fontweight="bold", color="#991B1B", ha="center", va="center",
                bbox=dict(boxstyle="square,pad=0.18", fc="#FEF2F2", ec="#DC2626", lw=0.6),
            )
            ax.text(
                5.0, 0.88, "Static flaws: 14 (unchanged)  |  BRR = 100% (0/1 DB reachable)",
                fontsize=7.1, color="#374151", ha="center", va="center",
            )

    fig.text(
        0.5, 0.025,
        "Note: Compensatory L3/L4 isolation blocks direct unauthorized ingress to postgres-db without removing static flaws; authorized API paths remain subject to L7 threats.",
        ha="center", fontsize=7.2, color="#4B5563", style="italic",
    )
    plt.tight_layout(rect=[0, 0.05, 1, 1], w_pad=1.6)
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_multi_llm_sod(csv_path: str, out_path: str) -> None:
    """Grouped boxplots + jittered points + mean diamonds (avoids symmetric SD below zero)."""
    rows = list(csv.DictReader(open(csv_path, encoding="utf-8")))
    by_mc = defaultdict(list)
    for r in rows:
        # Compute unrounded SOD directly from total_findings and loc
        sod = float(r["total_findings"]) / (float(r["loc"]) / 1000.0)
        by_mc[(r["model"], r["condition"])].append(sod)

    model_order = [
        ("openai/gpt-5.6-luna", "GPT-5.6-Luna"),
        ("anthropic/claude-haiku-5.5", "Claude-Haiku-5.5†"),
        ("gemini-4-hydrogen", "Gemini-4-Hydrogen"),
        ("openai/gpt-oss-120b", "GPT-OSS-120B"),
        ("openai/gpt-oss-20b", "GPT-OSS-20B‡"),
        ("qwen/qwen3.8-27b", "Qwen3.8-27B*"),
        ("nvidia/nemotron-3-ultra-550b-a55b:free", "Nemotron-550B"),
        ("baidu/ernie-5.5-flash-preview:free", "ERNIE-5.5-Flash"),
        ("particle-ai/particle-1:free", "Particle-1"),
    ]

    rng = random.Random(42)
    fig, ax = plt.subplots(figsize=(10.6, 4.7), dpi=300)
    fig.patch.set_facecolor("white")

    c1_color, c2_color = "#B91C1C", "#1D4ED8"
    offset = 0.19
    width = 0.31
    y_max = 0.0

    for i, (key, _) in enumerate(model_order):
        v1 = by_mc[(key, "C1")]
        v2 = by_mc[(key, "C2")]
        for vals, pos, col, fill in [
            (v1, i - offset, c1_color, "#FCA5A5"),
            (v2, i + offset, c2_color, "#93C5FD"),
        ]:
            bp = ax.boxplot(
                [vals],
                positions=[pos],
                widths=width,
                patch_artist=True,
                showfliers=False,
                medianprops=dict(color="#111827", linewidth=1.3),
                whiskerprops=dict(color=col, linewidth=0.95),
                capprops=dict(color=col, linewidth=0.95),
                boxprops=dict(facecolor=fill, edgecolor=col, linewidth=1.0, alpha=0.80),
            )
            # Jittered raw observations
            xs = [pos + rng.uniform(-0.085, 0.085) for _ in vals]
            ax.scatter(xs, vals, s=11, color=col, alpha=0.55, linewidths=0, zorder=3)
            # Mean diamond marker
            mean_v = statistics.mean(vals)
            ax.scatter([pos], [mean_v], s=26, marker="D", color="#111827", facecolor="white", linewidths=1.0, zorder=4)
            # Label mean cleanly ABOVE top of data/whisker (zero collision)
            top_v = max(vals)
            y_max = max(y_max, top_v)
            ax.text(pos, top_v + 2.2, f"{mean_v:.1f}", ha="center", va="bottom", fontsize=6.6, color=col, fontweight="bold")

    # Separator between primary (n=5) and auxiliary (n=2) cohorts
    ax.axvline(5.5, color="#6B7280", linestyle=":", linewidth=0.95)
    ax.text(2.5, y_max + 11.5, "Primary cohort (n = 5 runs/cell)", ha="center", fontsize=8.0, color="#374151", fontweight="bold")
    ax.text(7.0, y_max + 11.5, "Auxiliary :free cohort (n = 2)", ha="center", fontsize=8.0, color="#374151", fontweight="bold")

    ax.set_xticks(range(len(model_order)))
    ax.set_xticklabels([short for _, short in model_order], rotation=22, ha="right", fontsize=8.8)
    ax.set_ylabel("Security Occurrence Density (occ./kLoC)", fontsize=9.8)
    ax.set_title("Per-Model Security Occurrence Density (SOD): Zero-Shot (C1) vs. Secure Prompt (C2)", fontsize=10.8, fontweight="bold", pad=10)
    ax.set_xlim(-0.55, len(model_order) - 0.45)
    ax.set_ylim(-2.5, y_max + 16.5)
    ax.grid(axis="y", linestyle="--", linewidth=0.6, alpha=0.45)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)

    legend_handles = [
        patches.Patch(facecolor="#FCA5A5", edgecolor=c1_color, label="C1: Zero-Shot (box = IQR)"),
        patches.Patch(facecolor="#93C5FD", edgecolor=c2_color, label="C2: Secure Prompt (box = IQR)"),
        Line2D([0], [0], color="#111827", lw=1.3, label="Median"),
        Line2D([0], [0], marker="D", color="w", markeredgecolor="#111827", markerfacecolor="white", markersize=5.5, label="Mean (value printed above max)"),
    ]
    ax.legend(handles=legend_handles, loc="upper right", fontsize=7.6, frameon=True, facecolor="white", edgecolor="#D1D5DB", bbox_to_anchor=(1.0, 0.93))

    fig.text(
        0.5, 0.014,
        "*Qwen3.8-27B: 12/15 C2 runs failed (<tool_call>); n = 3 valid runs are app-crud only and omit K8s YAML.\n"
        "†Claude-Haiku-5.5: C2 rise driven by pinned stale CVEs (60 → 231), while IaC findings fell (85 → 34).  "
        "‡GPT-OSS-20B: only 5/15 (C1) and 2/15 (C2) complete 4-layer runs.",
        ha="center", va="bottom", fontsize=6.6, color="#4B5563", linespacing=1.35,
    )
    plt.tight_layout(rect=[0, 0.068, 1, 1])
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_edge_latency(
    single_seq_csv: str,
    multi_seq_csv: str,
    single_int_csv: str,
    multi_int_csv: str,
    out_path: str,
) -> None:
    """2x2 comparison: sequential A/B (top) vs. warmed-up randomized interleaved (bottom)."""
    ss = list(csv.DictReader(open(single_seq_csv, encoding="utf-8")))
    ms = list(csv.DictReader(open(multi_seq_csv, encoding="utf-8")))
    si = list(csv.DictReader(open(single_int_csv, encoding="utf-8")))
    mi = list(csv.DictReader(open(multi_int_csv, encoding="utf-8")))

    rng = random.Random(42)
    fig, axes = plt.subplots(2, 2, figsize=(9.4, 6.2), dpi=300)
    fig.patch.set_facecolor("white")

    panels = [
        (
            axes[0, 0],
            [float(r["avg_latency_ms"]) for r in ss if r["condition"] == "E1_flat"],
            [float(r["avg_latency_ms"]) for r in ss if r["condition"] == "E2_netpol"],
            ["E1: Flat", "E2: Policy"],
            "A) Single-Tier Sequential (+1.06%, p = 6.9e-6*)",
        ),
        (
            axes[0, 1],
            [float(r["avg_latency_ms"]) for r in ms if r["condition"] == "M1_flat"],
            [float(r["avg_latency_ms"]) for r in ms if r["condition"] == "M2_netpol"],
            ["M1: Flat", "M2: Policy"],
            "B) Three-Tier Sequential (+1.05%, p = 2.9e-5*)",
        ),
        (
            axes[1, 0],
            [float(r["avg_latency_ms"]) for r in si if r["condition"] == "E1_flat"],
            [float(r["avg_latency_ms"]) for r in si if r["condition"] == "E2_netpol"],
            ["E1: Flat", "E2: Policy"],
            "C) Single-Tier Interleaved (−0.25%, p = 0.315, NS)",
        ),
        (
            axes[1, 1],
            [float(r["avg_latency_ms"]) for r in mi if r["condition"] == "M1_flat"],
            [float(r["avg_latency_ms"]) for r in mi if r["condition"] == "M2_netpol"],
            ["M1: Flat", "M2: Policy"],
            "D) Three-Tier Interleaved (−0.20%, p = 0.697, NS)",
        ),
    ]
    fills = ["#FDBA74", "#86EFAC"]
    edges = ["#C2410C", "#15803D"]

    for ax, g1, g2, labels, title in panels:
        groups = [g1, g2]
        bp = ax.boxplot(
            groups,
            tick_labels=labels,
            patch_artist=True,
            widths=0.42,
            showfliers=False,
            medianprops=dict(color="#111827", linewidth=1.3),
        )
        for idx, (patch, fl, ed) in enumerate(zip(bp["boxes"], fills, edges)):
            patch.set_facecolor(fl)
            patch.set_edgecolor(ed)
            patch.set_linewidth(1.0)
            patch.set_alpha(0.80)
            vals = groups[idx]
            xs = [idx + 1 + rng.uniform(-0.10, 0.10) for _ in vals]
            ax.scatter(xs, vals, s=13, color=ed, alpha=0.55, linewidths=0, zorder=3)
            ax.scatter([idx + 1], [statistics.mean(vals)], s=26, marker="D", facecolor="white", edgecolor="#111827", linewidths=1.0, zorder=4)
        for idx in range(2):
            bp["whiskers"][2 * idx].set_color(edges[idx])
            bp["whiskers"][2 * idx + 1].set_color(edges[idx])
            bp["caps"][2 * idx].set_color(edges[idx])
            bp["caps"][2 * idx + 1].set_color(edges[idx])
        ax.set_title(title, fontsize=9.2, fontweight="bold")
        ax.set_ylabel("Average Latency (ms)", fontsize=8.8)
        ax.grid(axis="y", linestyle="--", linewidth=0.6, alpha=0.45)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)

    fig.suptitle("Sequential vs. Randomized Interleaved Edge Latency on Raspberry Pi 400 (N = 30 Runs/Condition)", fontsize=10.4, fontweight="bold", y=0.975)
    fig.text(
        0.5, 0.014,
        "Note: Truncated y-axes highlight small shifts. *Top row (A–B): sequential A/B exposed to order/warm-up drift (Mann–Whitney U).\n"
        "Bottom row (C–D): warmed-up randomized pairs (paired Wilcoxon; NS = non-significant; upper 95% CI ≤ +0.26%; zero thermal throttling 0x0).",
        ha="center", va="bottom", fontsize=6.8, color="#4B5563", style="italic", linespacing=1.35,
    )
    plt.tight_layout(rect=[0, 0.055, 1, 0.94])
    plt.savefig(out_path, dpi=300)
    plt.close(fig)


if __name__ == "__main__":
    plot_topology_c1a_c1b("paper/figures/networkpolicy-architecture_en.png")
    plot_multi_llm_sod("experiment/results/multi_llm_findings.csv", "paper/figures/multi_llm_sod.png")
    plot_edge_latency(
        "experiment/results/edge_benchmark.csv",
        "experiment/results/multitier_benchmark.csv",
        "experiment/results/edge_benchmark_interleaved.csv",
        "experiment/results/multitier_benchmark_interleaved.csv",
        "paper/figures/edge_latency_overhead.png",
    )
    print("Generated all three figures successfully.")
