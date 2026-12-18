#!/usr/bin/env python3
"""Generate publication-quality figures for SDNFV Final Project (B01).

Usage:
    python3 analysis/plot.py
    python3 analysis/plot.py --results-dir results --out-dir analysis/figures --seed 0
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


# Consistent colorblind-friendly palette
C_PAPER_2PC = "#7F9BB5"
C_OURS_2PC = "#1F5A96"
C_PAPER_SUB = "#F2B077"
C_OURS_SUB = "#D96B27"

C_DELETE = "#2C3E50"
C_BATCH = "#2980B9"
C_IDLE = "#8E44AD"
C_IDLE_HALF = "#D35400"
C_IDLE_ING = "#C0392B"
C_SUBSET = "#27AE60"
C_NAIVE = "#95A5A6"
C_CNT_TRUST = "#E67E22"
C_CNT_GUARD = "#16A085"
C_CNT_SETTLE = "#3498DB"


def configure_style() -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "axes.titlesize": 11.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 10.5,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linestyle": "--",
        "legend.frameon": True,
        "legend.framealpha": 0.94,
        "legend.edgecolor": "#CCCCCC",
        "figure.dpi": 200,
        "savefig.dpi": 300,
        "savefig.bbox": "tight",
    })


def plot_fig1_table2(results_dir: Path, out_dir: Path) -> bool:
    """Fig 1: Paper-scale Table 2 reproduction (2PC vs. Subset, Ops & Max OH)."""
    path = results_dir / "table2_comparison.json"
    if not path.exists():
        print(f"[skip] {path} not found")
        return False

    with path.open("r", encoding="utf-8") as f:
        rows = json.load(f)

    order = ["hosts", "routes", "both"]
    paper_rows = {r["scenario"]: r for r in rows if r["scale"] == "paper"}
    if not all(s in paper_rows for s in order):
        print("[skip] paper-scale rows incomplete in table2_comparison.json")
        return False

    labels = ["Hosts", "Routes", "Both"]
    x = np.arange(len(order))
    w = 0.20

    p_2pc_ops = [paper_rows[s]["paper_2pc_ops"] / 1e3 for s in order]
    o_2pc_ops = [paper_rows[s]["2pc_ops"] / 1e3 for s in order]
    p_sub_ops = [paper_rows[s]["paper_subset_ops"] / 1e3 for s in order]
    o_sub_ops = [paper_rows[s]["subset_ops"] / 1e3 for s in order]
    o_sub_pct = [paper_rows[s]["subset_ops_pct"] for s in order]
    p_sub_pct = [paper_rows[s]["paper_subset_ops_pct"] for s in order]

    p_2pc_oh = [paper_rows[s]["paper_2pc_max_overhead_pct"] for s in order]
    o_2pc_oh = [paper_rows[s]["2pc_max_overhead_pct"] for s in order]
    p_sub_oh = [paper_rows[s]["paper_subset_max_overhead_pct"] for s in order]
    o_sub_oh = [paper_rows[s]["subset_max_overhead_pct"] for s in order]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.7))

    # Left: Ops
    b1 = ax1.bar(x - 1.5 * w, p_2pc_ops, w, label="Paper 2PC", color=C_PAPER_2PC, edgecolor="white")
    b2 = ax1.bar(x - 0.5 * w, o_2pc_ops, w, label="Ours 2PC", color=C_OURS_2PC, edgecolor="white")
    b3 = ax1.bar(x + 0.5 * w, p_sub_ops, w, label="Paper Subset", color=C_PAPER_SUB, edgecolor="white")
    b4 = ax1.bar(x + 1.5 * w, o_sub_ops, w, label="Ours Subset", color=C_OURS_SUB, edgecolor="white")

    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, h + 4, f"{h:.0f}k",
                     ha="center", va="bottom", fontsize=7.8)
    for bar, pct in zip(b3, p_sub_pct):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 4, f"{h:.0f}k\n({pct:.0f}%)",
                 ha="center", va="bottom", fontsize=7.2, color="#7A4315")
    for bar, pct in zip(b4, o_sub_pct):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 4, f"{h:.0f}k\n({pct:.1f}%)",
                 ha="center", va="bottom", fontsize=7.2, fontweight="bold", color="#A04000")

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels)
    ax1.set_ylabel("Flow Operations per Update (×10³)")
    ax1.set_title("(a) Update Operations (Paper-Scale: 48 sw / 192 hosts)")
    ax1.set_ylim(0, max(max(p_2pc_ops), max(o_2pc_ops)) * 1.24)
    ax1.set_axisbelow(True)
    ax1.legend(loc="upper right", fontsize=8.5, ncol=2)

    # Right: Max Overhead
    r1 = ax2.bar(x - 1.5 * w, p_2pc_oh, w, label="Paper 2PC", color=C_PAPER_2PC, edgecolor="white")
    r2 = ax2.bar(x - 0.5 * w, o_2pc_oh, w, label="Ours 2PC", color=C_OURS_2PC, edgecolor="white")
    r3 = ax2.bar(x + 0.5 * w, p_sub_oh, w, label="Paper Subset", color=C_PAPER_SUB, edgecolor="white")
    r4 = ax2.bar(x + 1.5 * w, o_sub_oh, w, label="Ours Subset", color=C_OURS_SUB, edgecolor="white")

    for bars, is_paper in ((r1, True), (r2, False), (r3, True), (r4, False)):
        for bar in bars:
            h = bar.get_height()
            txt = f"{h:.0f}%" if is_paper else f"{h:.1f}%"
            ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.6, txt,
                     ha="center", va="bottom", fontsize=7.4)

    ax2.set_xticks(x)
    ax2.set_xticklabels(labels)
    ax2.set_ylabel("Max Switch Flow-Table Overhead (%)")
    ax2.set_title("(b) Peak Flow-Table Overhead (10-Seed Mean)")
    ax2.set_ylim(0, 124)
    ax2.set_axisbelow(True)
    ax2.legend(loc="upper right", fontsize=8.5, ncol=2)

    fig.suptitle("SIGCOMM 2012 Table 2 Reproduction: Fat Tree × Routing", fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig1_table2_reproduction.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}")
    return True


def plot_fig2_mininet_matrix(results_dir: Path, out_dir: Path) -> bool:
    """Fig 2: Mininet dev-scale matrix (Ops breakdown, Extra Rule-Seconds, Violations)."""
    path = results_dir / "mininet_summary.csv"
    if not path.exists():
        print(f"[skip] {path} not found")
        return False

    df = pd.read_csv(path)
    scenarios = ["hosts", "routes", "both"]
    s_labels = ["Hosts", "Routes", "Both"]
    combos = [
        ("2pc", "delete", "2PC / delete", C_DELETE),
        ("2pc", "batch", "2PC / batch", C_BATCH),
        ("2pc", "idle", "2PC / idle (T=D=2s)", C_IDLE),
        ("subset", "delete", "Subset / delete", C_SUBSET),
        ("naive", "delete", "Naive (baseline)", C_NAIVE),
    ]

    x = np.arange(len(scenarios))
    w = 0.16

    fig, axes = plt.subplots(1, 3, figsize=(15.5, 4.6))

    # Panel (a): Total Ops with Cleanup Msgs hatched on top
    ax = axes[0]
    for i, (strat, cln, lbl, col) in enumerate(combos):
        offset = (i - (len(combos) - 1) / 2) * w
        sub = df[(df["strategy"] == strat) & (df["cleanup"] == cln)].set_index("scenario")
        total = np.array([sub.loc[s, "ops_per_update"] for s in scenarios])
        clean = np.array([sub.loc[s, "cleanup_msgs_per_update"] for s in scenarios])
        install = total - clean
        ax.bar(x + offset, install, w, color=col, edgecolor="white", label=lbl)
        ax.bar(x + offset, clean, w, bottom=install, color=col, alpha=0.45,
               edgecolor="white", hatch="///")
    ax.set_xticks(x)
    ax.set_xticklabels(s_labels)
    ax.set_ylabel("FlowMod Messages / Update")
    ax.set_title("(a) Ops Breakdown (Hatched = Cleanup Msgs)")
    ax.set_ylim(0, 2320)
    ax.set_axisbelow(True)
    ax.legend(loc="upper right", fontsize=8)

    # Panel (b): Extra Rule-Seconds
    ax = axes[1]
    for i, (strat, cln, lbl, col) in enumerate(combos):
        offset = (i - (len(combos) - 1) / 2) * w
        sub = df[(df["strategy"] == strat) & (df["cleanup"] == cln)].set_index("scenario")
        vals = [sub.loc[s, "extra_rule_seconds"] for s in scenarios]
        bars = ax.bar(x + offset, vals, w, color=col, edgecolor="white", label=lbl)
        for bar in bars:
            h = bar.get_height()
            if h > 0:
                ax.text(bar.get_x() + bar.get_width() / 2, h + 28, f"{h:.0f}",
                        ha="center", va="bottom", fontsize=7.4, rotation=90)
    ax.set_xticks(x)
    ax.set_xticklabels(s_labels)
    ax.set_ylabel("Extra Rule-Seconds (Rules × s)")
    ax.set_title("(b) Integrated Rule-Table Overhead")
    ax.set_ylim(0, 2450)
    ax.set_axisbelow(True)

    # Panel (c): Consistency Violations
    ax = axes[2]
    df["violations"] = df["mixed"] + df["truncated"] + df["unexpected_drop"]
    for i, (strat, cln, lbl, col) in enumerate(combos):
        offset = (i - (len(combos) - 1) / 2) * w
        sub = df[(df["strategy"] == strat) & (df["cleanup"] == cln)].set_index("scenario")
        vals = [sub.loc[s, "violations"] for s in scenarios]
        bars = ax.bar(x + offset, vals, w, color=col, edgecolor="white", label=lbl)
        for bar in bars:
            h = bar.get_height()
            if h > 0:
                ax.text(bar.get_x() + bar.get_width() / 2, h + 5, f"{int(h)}",
                        ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#B03A2E")
    ax.set_xticks(x)
    ax.set_xticklabels(s_labels)
    ax.set_ylabel("Consistency Violations (Packets, 3 Seeds)")
    ax.set_title("(c) Per-Packet Consistency Violations")
    ax.set_ylim(0, 260)
    ax.set_axisbelow(True)
    ax.text(0.03, 0.87, "All 2PC & Subset runs:\n0 violations across 477k probes",
            transform=ax.transAxes, fontsize=8.5,
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#E8F8F5", edgecolor="#16A085"))

    fig.suptitle("Mininet + OVS Validation Matrix (dev-scale, 3 Seeds per Config)", fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig2_mininet_matrix.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}")
    return True


def plot_fig3_arm_and_counter(results_dir: Path, out_dir: Path) -> bool:
    """Fig 3: Soft Timeout arm timing vs. Counter-based cleanup (overhead vs. safety)."""
    arm_path = results_dir / "mininet_arm_summary.csv"
    cnt_path = results_dir / "mininet_counter_summary.csv"
    if not arm_path.exists() or not cnt_path.exists():
        print("[skip] mininet_arm_summary.csv or mininet_counter_summary.csv not found")
        return False

    arm = pd.read_csv(arm_path)
    cnt = pd.read_csv(cnt_path)
    arm["total_viol"] = arm["busy_violations"] + arm["sparse_violations"]
    cnt["total_viol"] = cnt["busy_violations"] + cnt["sparse_violations"]

    delays = [0.0, 100.0, 300.0]
    d_labels = ["0 ms", "100 ms", "300 ms"]
    x = np.arange(len(delays))

    series = [
        ("delete (D=2s)", arm[(arm["cleanup"] == "delete") & (arm["drain_sec"] == 2.0)], C_DELETE),
        ("idle (D=2s)", arm[(arm["cleanup"] == "idle") & (arm["drain_sec"] == 2.0)], C_IDLE),
        ("idle_half (D/2=1s)", arm[(arm["cleanup"] == "idle_half") & (arm["drain_sec"] == 2.0)], C_IDLE_HALF),
        ("idle_ingress (0s)", arm[(arm["cleanup"] == "idle_ingress") & (arm["drain_sec"] == 2.0)], C_IDLE_ING),
        ("counter (settle 1s)", cnt[(cnt["counter_settle_sec"] == 1.0)], C_CNT_SETTLE),
        ("counter (guarded 0.5s)", cnt[(cnt["counter_guard_sec"] == 0.5)], C_CNT_GUARD),
        ("counter (trust)", cnt[(cnt["counter_settle_sec"] == 0.0) & (cnt["counter_guard_sec"] == 0.0)], C_CNT_TRUST),
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.8, 5.4), gridspec_kw={"width_ratios": [1.18, 1.05]})

    # Panel (a): Extra Rule-Seconds across Link Delays
    w = 0.115
    for i, (lbl, sub, col) in enumerate(series):
        sub_idx = sub.set_index("link_delay_ms")
        vals = [sub_idx.loc[d, "extra_rule_seconds"] for d in delays]
        viols = [int(sub_idx.loc[d, "total_viol"]) for d in delays]
        offset = (i - (len(series) - 1) / 2) * w
        bars = ax1.bar(x + offset, vals, w, color=col, edgecolor="white", label=lbl)
        for bar, v in zip(bars, viols):
            h = bar.get_height()
            if v > 0:
                ax1.text(bar.get_x() + bar.get_width() / 2, h + 28, f"✗{v}",
                         ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#C0392B")

    ax1.set_xticks(x)
    ax1.set_xticklabels(d_labels)
    ax1.set_xlabel("Per-Link One-Way Delay (max 4 hops → up to 1.2 s flight time)")
    ax1.set_ylabel("Extra Rule-Seconds (Rules × s)")
    ax1.set_title("(a) Overhead vs. Link Delay (✗N = Consistency Violations)")
    ax1.set_ylim(0, 2580)
    ax1.set_axisbelow(True)
    ax1.legend(loc="upper center", fontsize=8.0, ncol=3)

    # Panel (b): Safety vs. Overhead Tradeoff at 300 ms Link Delay
    arm300 = arm[arm["link_delay_ms"] == 300.0]
    cnt300 = cnt[cnt["link_delay_ms"] == 300.0]

    points = []
    for _, r in arm300.iterrows():
        cln = r["cleanup"]
        d = r["drain_sec"]
        if cln == "delete":
            name = f"delete (D={d:g}s)"
            col, mk = C_DELETE, "s"
        elif cln == "idle":
            name = "idle (D=2s)"
            col, mk = C_IDLE, "D"
        elif cln == "idle_half":
            name = f"idle_half (D={d:g}s)"
            col, mk = C_IDLE_HALF, "^"
        else:
            name = "idle_ingress (0s)"
            col, mk = C_IDLE_ING, "v"
        points.append((r["extra_rule_seconds"], r["total_viol"], name, col, mk,
                       int(r["busy_violations"]), int(r["sparse_violations"])))

    for _, r in cnt300.iterrows():
        if r["counter_guard_sec"] == 0.5:
            name, col, mk = "counter (guarded 0.5s)", C_CNT_GUARD, "*"
        elif r["counter_settle_sec"] == 1.0:
            name, col, mk = "counter (settle 1s)", C_CNT_SETTLE, "P"
        else:
            name, col, mk = "counter (trust)", C_CNT_TRUST, "o"
        points.append((r["extra_rule_seconds"], r["total_viol"], name, col, mk,
                       int(r["busy_violations"]), int(r["sparse_violations"])))

    # Shaded safe band around y = 0
    ax2.axhspan(-0.62, 0.42, color="#E8F8F5", alpha=0.88, zorder=0)
    ax2.axhline(0, color="#16A085", linestyle="--", linewidth=1, zorder=1)
    ax2.text(190, 0.14, "Zero-Violation Safe Region", fontsize=8.3, color="#0E6251", fontweight="bold")

    # Non-overlapping label coordinates (data coords for safe-zone points, offsets for unsafe)
    abs_pos = {
        "delete (D=1s)": (935, 1.7),
        "idle_half (D=2s)": (840, -0.50),
        "counter (guarded 0.5s)": (1240, 4.2),
        "counter (settle 1s)": (1345, -0.50),
        "delete (D=2s)": (1720, 2.2),
        "idle (D=2s)": (1815, -0.50),
    }
    rel_pos = {
        "counter (trust)": (10, -2),
        "idle_ingress (0s)": (10, -8),
        "idle_half (D=1s)": (10, -6),
        "delete (D=0.5s)": (10, -6),
        "delete (D=0s)": (10, -6),
    }

    for ex, viol, name, col, mk, bv, sv in points:
        sz = 200 if mk == "*" else 78
        ax2.scatter(ex, viol, color=col, marker=mk, s=sz, edgecolor="black", linewidth=0.7, zorder=4)
        tag = name
        if viol > 0:
            tag += f"\n({sv} sparse)" if bv == 0 else f"\n({bv} busy, {sv} sparse)"

        is_star = name == "counter (guarded 0.5s)"
        if name in abs_pos:
            tx, ty = abs_pos[name]
            ax2.annotate(
                tag,
                xy=(ex, viol),
                xytext=(tx, ty),
                textcoords="data",
                fontsize=7.7,
                fontweight="bold" if is_star else "normal",
                color="#0E6251" if is_star else "#222222",
                arrowprops=dict(arrowstyle="->", color="#16A085" if is_star else "#888888", lw=0.8),
            )
        else:
            dx, dy = rel_pos.get(name, (8, 4))
            ax2.annotate(
                tag,
                xy=(ex, viol),
                xytext=(dx, dy),
                textcoords="offset points",
                fontsize=7.7,
                color="#222222",
            )

    ax2.set_yscale("symlog", linthresh=1.0)
    ax2.set_ylim(-0.68, 30000)
    ax2.set_xlim(150, 2120)
    ax2.set_xlabel("Extra Rule-Seconds (Lower = Less Table Overhead)")
    ax2.set_ylabel("Total Violated Packets (symlog scale, 5 Seeds)")
    ax2.set_title("(b) Safety–Overhead Tradeoff at 300 ms Link Delay")
    ax2.set_axisbelow(True)

    fig.suptitle("Soft Timeout Arm Timing vs. Counter-Based Cleanup (2PC Routes, 5 Seeds)", fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig3_arm_counter_tradeoff.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}")
    return True


def _load_step0(csv_path: Path) -> pd.DataFrame | None:
    if not csv_path.exists():
        return None
    df = pd.read_csv(csv_path)
    if "step" in df.columns:
        df = df[df["step"] == 0].copy()
    if df.empty:
        return None
    df["t_rel"] = df["t_sec"] - df["t_sec"].iloc[0]
    return df


def plot_fig4_timeseries(results_dir: Path, out_dir: Path, seed: int = 0) -> bool:
    """Fig 4: Extra flow rules over time (Update 1: C0 -> C1)."""
    base_dir = results_dir / "mininet"
    p_a_curves = [
        ("2PC / delete", base_dir / f"timeseries_dev_routes_seed{seed}.csv", C_DELETE, "-", 2.0),
        ("2PC / batch", base_dir / f"timeseries_dev_routes_seed{seed}_2pc_batch.csv", C_BATCH, "--", 1.8),
        ("2PC / idle (T=D=2s)", base_dir / f"timeseries_dev_routes_seed{seed}_2pc_idle.csv", C_IDLE, ":", 2.0),
        ("Subset / delete", base_dir / f"timeseries_dev_routes_seed{seed}_subset_delete.csv", C_SUBSET, "-", 2.2),
    ]

    arm300 = results_dir / "mininet_arm" / "delay300"
    cnt300_g = results_dir / "mininet_counter" / "guarded" / "delay300"
    cnt300_t = results_dir / "mininet_counter" / "trust" / "delay300"
    p_b_curves = [
        ("delete (D=2s) [safe]", arm300 / f"timeseries_dev_routes_seed{seed}.csv", C_DELETE, "-", 2.0),
        ("idle_half (D/2=1s) [safe@D=2]", arm300 / f"timeseries_dev_routes_seed{seed}_2pc_idle_half.csv", C_IDLE_HALF, "-.", 1.9),
        ("idle_ingress (0s) [unsafe]", arm300 / f"timeseries_dev_routes_seed{seed}_2pc_idle_ingress.csv", C_IDLE_ING, "--", 1.8),
        ("counter (guarded 0.5s) [safe]", cnt300_g / f"timeseries_dev_routes_seed{seed}_2pc_counter.csv", C_CNT_GUARD, "-", 2.3),
        ("counter (trust) [1 viol.]", cnt300_t / f"timeseries_dev_routes_seed{seed}_2pc_counter.csv", C_CNT_TRUST, ":", 1.8),
    ]

    a_loaded = [(lbl, _load_step0(p), col, ls, lw) for lbl, p, col, ls, lw in p_a_curves]
    b_loaded = [(lbl, _load_step0(p), col, ls, lw) for lbl, p, col, ls, lw in p_b_curves]
    a_loaded = [item for item in a_loaded if item[1] is not None]
    b_loaded = [item for item in b_loaded if item[1] is not None]

    if not a_loaded and not b_loaded:
        print("[skip] No timeseries CSVs found for Fig 4")
        return False

    all_max_y = max(
        [float(df["extra_rules"].max()) for _, df, _, _, _ in (a_loaded + b_loaded)],
        default=1050.0,
    )
    y_top = max(1320.0, all_max_y * 1.32)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.8, 5.0), sharey=True)

    for lbl, df, col, ls, lw in a_loaded:
        ax1.plot(df["t_rel"], df["extra_rules"], label=lbl, color=col, linestyle=ls, linewidth=lw)
        if "Subset" in lbl:
            ax1.fill_between(df["t_rel"], 0, df["extra_rules"], color=col, alpha=0.12)
    ax1.set_xlabel("Time Since Update Start (s)")
    ax1.set_ylabel("Extra Flow Rules Across 20 Switches")
    ax1.set_title(f"(a) 2PC vs. Subset (Routes, 0 ms Delay, seed={seed})")
    ax1.legend(loc="upper right", fontsize=8.5, ncol=2)

    for lbl, df, col, ls, lw in b_loaded:
        ax2.plot(df["t_rel"], df["extra_rules"], label=lbl, color=col, linestyle=ls, linewidth=lw)
        if "guarded" in lbl:
            ax2.fill_between(df["t_rel"], 0, df["extra_rules"], color=col, alpha=0.14)
            peak_v = float(df["extra_rules"].max())
            peak_rows = df[df["extra_rules"] >= peak_v - 1e-6]
            peak_t = float(peak_rows["t_rel"].mean())
            if peak_v > 900:
                ax2.annotate(
                    "ADD_ABOVE\n(+224 shadowed ingress)",
                    xy=(peak_t, peak_v),
                    xytext=(0.08, peak_v + 135),
                    fontsize=8.0,
                    fontweight="bold",
                    color="#0E6251",
                    arrowprops=dict(arrowstyle="->", color="#16A085", lw=1.0),
                )
    ax2.set_xlabel("Time Since Update Start (s)")
    ax2.set_title(f"(b) 2PC Cleanup Dynamics (Routes, 300 ms Delay, seed={seed})")
    ax2.set_ylim(-30, y_top)
    ax2.legend(loc="upper right", fontsize=8.2)

    fig.suptitle("Flow-Table Overhead Over Time (Update 1: C0 → C1)", fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig4_overhead_timeseries.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate experiment figures from results/")
    parser.add_argument("--results-dir", type=Path, default=Path("results"))
    parser.add_argument("--out-dir", type=Path, default=Path("analysis/figures"))
    parser.add_argument("--seed", type=int, default=0, help="Seed used for timeseries curves")
    args = parser.parse_args()

    configure_style()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    plot_fig1_table2(args.results_dir, args.out_dir)
    plot_fig2_mininet_matrix(args.results_dir, args.out_dir)
    plot_fig3_arm_and_counter(args.results_dir, args.out_dir)
    plot_fig4_timeseries(args.results_dir, args.out_dir, seed=args.seed)


if __name__ == "__main__":
    main()
