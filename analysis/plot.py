#!/usr/bin/env python3
"""Generate publication-quality figures with mean +/- 1 SD error bars for SDNFV Final Project (B01).

Usage:
    python analysis/plot.py
    python analysis/plot.py --results-dir results --out-dir analysis/figures --seed 0
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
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

ERR_KW = dict(ecolor="#222222", elinewidth=1.1, capsize=2.8, capthick=1.0, zorder=5)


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


def _sample_std(vals: list[float]) -> float:
    if len(vals) <= 1:
        return 0.0
    return float(np.std(vals, ddof=1))


def _pick_col(
    df: pd.DataFrame,
    exact: list[str],
    substrs: list[tuple[str, ...]] | None = None,
    numeric_only: bool = True,
) -> str | None:
    """Flexibly resolve a DataFrame column name from exact aliases or substring patterns."""
    cols = list(df.columns)
    for name in exact:
        if name in cols:
            if not numeric_only or pd.api.types.is_numeric_dtype(df[name]):
                return name
    if substrs:
        for req_parts in substrs:
            for c in cols:
                cl = c.lower()
                if all(p in cl for p in req_parts):
                    if not numeric_only or pd.api.types.is_numeric_dtype(df[c]):
                        return c
    return None


def _step_msg_sum(step: dict) -> float | None:
    msgs = step.get("messages")
    if isinstance(msgs, dict) and msgs:
        vals = [float(v) for k, v in msgs.items()
                if isinstance(v, (int, float)) and "barrier" not in str(k).lower()]
        if vals:
            return float(sum(vals))
    return None


def _step_ops_total(step: dict) -> float:
    if step.get("measured_ops_total") is not None:
        return float(step["measured_ops_total"])
    if step.get("sim_ops_total") is not None:
        return float(step["sim_ops_total"])
    ms = _step_msg_sum(step)
    return ms if ms is not None else 0.0


def _extract_delay_ms(path: Path, data: dict) -> float:
    if data.get("link_delay_ms") is not None:
        return float(data["link_delay_ms"])
    for part in path.parts:
        m = re.match(r"^delay(\d+(?:\.\d+)?)", part)
        if m:
            return float(m.group(1))
    return 0.0


def _collect_mininet_matrix_stats(
    results_dir: Path,
) -> dict[tuple[str, str, str], dict[str, float]]:
    """Compute across-seed mean & SD from results/mininet/mininet_verify_*.json."""
    mdir = results_dir / "mininet"
    if not mdir.exists():
        return {}

    g_ops_tot: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    g_msg_sum: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    g_cln: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    g_ers: dict[tuple[str, str, str], list[float]] = defaultdict(list)

    for jf in sorted(mdir.glob("mininet_verify_*.json")):
        try:
            d = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        steps = d.get("steps") or []
        if not steps:
            continue
        key = (
            str(d.get("scenario", "")),
            str(d.get("strategy", "")),
            str(d.get("cleanup", "")),
        )
        g_ops_tot[key].append(float(np.mean([_step_ops_total(st) for st in steps])))
        ms_vals = [_step_msg_sum(st) for st in steps]
        if all(v is not None for v in ms_vals):
            g_msg_sum[key].append(float(np.mean(ms_vals)))  # type: ignore[arg-type]
        else:
            g_msg_sum[key].append(g_ops_tot[key][-1])
        g_cln[key].append(float(np.mean([float(st.get("cleanup_messages", 0.0)) for st in steps])))
        g_ers[key].append(float(np.mean([float(st.get("extra_rule_seconds", 0.0)) for st in steps])))

    out: dict[tuple[str, str, str], dict[str, float]] = {}
    for k in g_ops_tot:
        out[k] = {
            "ops_tot_mean": float(np.mean(g_ops_tot[k])),
            "ops_tot_std": _sample_std(g_ops_tot[k]),
            "msg_sum_mean": float(np.mean(g_msg_sum[k])),
            "msg_sum_std": _sample_std(g_msg_sum[k]),
            "cln_mean": float(np.mean(g_cln[k])),
            "ers_mean": float(np.mean(g_ers[k])),
            "ers_std": _sample_std(g_ers[k]),
            "n": float(len(g_ops_tot[k])),
        }
    return out


def _collect_arm_stds(results_dir: Path) -> dict[tuple[str, float, float], float]:
    """Compute across-seed SD of extra_rule_seconds keyed by (cleanup, drain_sec, link_delay_ms)."""
    adir = results_dir / "mininet_arm"
    if not adir.exists():
        return {}

    grouped: dict[tuple[str, float, float], list[float]] = defaultdict(list)
    for jf in sorted(adir.rglob("mininet_verify_*.json")):
        try:
            d = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        steps = d.get("steps") or []
        if not steps:
            continue
        cleanup = str(d.get("cleanup", ""))
        drain = round(float(d.get("drain_sec", 0.0)), 3)
        delay = round(_extract_delay_ms(jf, d), 3)
        seed_ers = float(np.mean([float(st.get("extra_rule_seconds", 0.0)) for st in steps]))
        grouped[(cleanup, drain, delay)].append(seed_ers)

    return {k: _sample_std(v) for k, v in grouped.items()}


def _collect_counter_stds(results_dir: Path) -> dict[tuple[float, float, float], float]:
    """Compute across-seed SD of extra_rule_seconds keyed by (settle_sec, guard_sec, link_delay_ms)."""
    cdir = results_dir / "mininet_counter"
    if not cdir.exists():
        return {}

    grouped: dict[tuple[float, float, float], list[float]] = defaultdict(list)
    for jf in sorted(cdir.rglob("mininet_verify_*.json")):
        try:
            d = json.loads(jf.read_text(encoding="utf-8"))
        except Exception:
            continue
        steps = d.get("steps") or []
        if not steps:
            continue
        settle = round(float(d.get("counter_settle_sec", 0.0)), 3)
        guard = round(float(d.get("counter_guard_sec", 0.0)), 3)
        delay = round(_extract_delay_ms(jf, d), 3)
        seed_ers = float(np.mean([float(st.get("extra_rule_seconds", 0.0)) for st in steps]))
        grouped[(settle, guard, delay)].append(seed_ers)

    return {k: _sample_std(v) for k, v in grouped.items()}


def _load_paper_stds(results_dir: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    """Load paper-scale 10-seed SDs from baseline_2pc_summary.json and subset_summary.json."""
    std_2pc: dict[str, dict] = {}
    std_sub: dict[str, dict] = {}

    p2 = results_dir / "baseline_2pc_summary.json"
    if p2.exists():
        for r in json.loads(p2.read_text(encoding="utf-8")):
            if r.get("scale") == "paper":
                std_2pc[r["scenario"]] = r

    ps = results_dir / "subset_summary.json"
    if ps.exists():
        for r in json.loads(ps.read_text(encoding="utf-8")):
            if r.get("scale") == "paper":
                std_sub[r["scenario"]] = r

    return std_2pc, std_sub


def _get_busy_sparse_viols(row: pd.Series, df: pd.DataFrame) -> tuple[int, int]:
    """Extract (busy_violations, sparse_violations) regardless of exact CSV column naming."""
    b_col = _pick_col(
        df,
        ["busy_violations", "busy_viol", "busy_bad", "busy_failed", "busy_truncated"],
        [("busy", "viol"), ("busy", "bad"), ("busy", "trunc"), ("busy", "drop"), ("busy", "fail")],
    )
    s_col = _pick_col(
        df,
        ["sparse_violations", "sparse_viol", "sparse_bad", "sparse_failed", "sparse_truncated"],
        [("sparse", "viol"), ("sparse", "bad"), ("sparse", "trunc"), ("sparse", "drop"), ("sparse", "fail")],
    )
    if b_col is not None and s_col is not None:
        return int(row[b_col]), int(row[s_col])

    tot = 0
    for c in ("mixed", "truncated", "unexpected_drop"):
        if c in df.columns:
            tot += int(row[c])
    if tot == 0:
        v_col = _pick_col(df, ["violations", "total_violations"], [("viol",)])
        if v_col is not None:
            tot = int(row[v_col])
    return 0, tot


def _match_counter_row(cnt: pd.DataFrame, settle: float, guard: float, delay: float) -> pd.DataFrame:
    """Find matching row in mininet_counter_summary.csv by settle/guard or variant name."""
    d_col = _pick_col(cnt, ["link_delay_ms", "delay_ms", "delay"])
    if d_col is None:
        return cnt.iloc[0:0]
    mask = np.isclose(cnt[d_col].astype(float), delay, atol=1e-3)

    s_col = _pick_col(cnt, ["counter_settle_sec", "settle_sec", "settle"])
    g_col = _pick_col(cnt, ["counter_guard_sec", "guard_sec", "guard"])
    if s_col is not None and g_col is not None:
        mask &= np.isclose(cnt[s_col].astype(float), settle, atol=1e-3)
        mask &= np.isclose(cnt[g_col].astype(float), guard, atol=1e-3)
        return cnt[mask]

    v_col = _pick_col(cnt, ["variant", "mode", "counter_variant", "name"], numeric_only=False)
    if v_col is not None:
        if settle > 0:
            target = "settle"
        elif guard > 0:
            target = "guarded"
        else:
            target = "trust"
        mask &= cnt[v_col].astype(str).str.lower().str.contains(target)
        return cnt[mask]

    return cnt.iloc[0:0]


def plot_fig1_table2(results_dir: Path, out_dir: Path) -> bool:
    """Fig 1: Paper-scale Table 2 reproduction (2PC vs. Subset, Ops & Max OH, mean +/- SD)."""
    path = results_dir / "table2_comparison.json"
    if not path.exists():
        print(f"[skip] {path} not found")
        return False

    rows = json.loads(path.read_text(encoding="utf-8"))
    order = ["hosts", "routes", "both"]
    paper_rows = {r["scenario"]: r for r in rows if r["scale"] == "paper"}
    if not all(s in paper_rows for s in order):
        print("[skip] paper-scale rows incomplete in table2_comparison.json")
        return False

    std_2pc, std_sub = _load_paper_stds(results_dir)

    labels = ["Hosts", "Routes", "Both"]
    x = np.arange(len(order))
    w = 0.20

    p_2pc_ops = [paper_rows[s]["paper_2pc_ops"] / 1e3 for s in order]
    o_2pc_ops = [paper_rows[s]["2pc_ops"] / 1e3 for s in order]
    o_2pc_ops_sd = [std_2pc.get(s, {}).get("ops_total_avg_std", 0.0) / 1e3 for s in order]

    p_sub_ops = [paper_rows[s]["paper_subset_ops"] / 1e3 for s in order]
    o_sub_ops = [paper_rows[s]["subset_ops"] / 1e3 for s in order]
    o_sub_ops_sd = [std_sub.get(s, {}).get("ops_total_avg_std", 0.0) / 1e3 for s in order]

    o_sub_pct = [paper_rows[s]["subset_ops_pct"] for s in order]
    p_sub_pct = [paper_rows[s]["paper_subset_ops_pct"] for s in order]

    p_2pc_oh = [paper_rows[s]["paper_2pc_max_overhead_pct"] for s in order]
    o_2pc_oh = [paper_rows[s]["2pc_max_overhead_pct"] for s in order]
    o_2pc_oh_sd = [std_2pc.get(s, {}).get("max_overhead_pct_std", 0.0) for s in order]

    p_sub_oh = [paper_rows[s]["paper_subset_max_overhead_pct"] for s in order]
    o_sub_oh = [paper_rows[s]["subset_max_overhead_pct"] for s in order]
    o_sub_oh_sd = [std_sub.get(s, {}).get("max_overhead_pct_std", 0.0) for s in order]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.6, 4.7))

    # (a) Update Operations
    b1 = ax1.bar(x - 1.5 * w, p_2pc_ops, w, label="Paper 2PC", color=C_PAPER_2PC, edgecolor="white")
    b2 = ax1.bar(
        x - 0.5 * w, o_2pc_ops, w, yerr=o_2pc_ops_sd, error_kw=ERR_KW,
        label="Ours 2PC (mean ± SD)", color=C_OURS_2PC, edgecolor="white",
    )
    b3 = ax1.bar(x + 0.5 * w, p_sub_ops, w, label="Paper Subset", color=C_PAPER_SUB, edgecolor="white")
    b4 = ax1.bar(
        x + 1.5 * w, o_sub_ops, w, yerr=o_sub_ops_sd, error_kw=ERR_KW,
        label="Ours Subset (mean ± SD)", color=C_OURS_SUB, edgecolor="white",
    )

    for bar in b1:
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 5, f"{h:.0f}k",
                 ha="center", va="bottom", fontsize=8.2, color="#333333")
    for bar, sd in zip(b2, o_2pc_ops_sd):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + sd + 5, f"{h:.0f}k",
                 ha="center", va="bottom", fontsize=8.2, color="#1F5A96", fontweight="bold")
    for bar, pct in zip(b3, p_sub_pct):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 5, f"{h:.0f}k\n({pct:.0f}%)",
                 ha="center", va="bottom", fontsize=7.8, color="#7A4B1E")
    for bar, sd, pct in zip(b4, o_sub_ops_sd, o_sub_pct):
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + sd + 5, f"{h:.0f}k\n({pct:.1f}%)",
                 ha="center", va="bottom", fontsize=7.8, fontweight="bold", color="#9A3F10")

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=10.5)
    ax1.set_ylabel("Flow Operations per Update (×10³)")
    ax1.set_ylim(0, 360)
    ax1.set_title("(a) Update Operations (Paper-Scale: 48 sw / 192 hosts)")
    ax1.legend(ncol=2, loc="upper right", fontsize=8.3)

    # (b) Peak Flow-Table Overhead
    b5 = ax2.bar(x - 1.5 * w, p_2pc_oh, w, label="Paper 2PC", color=C_PAPER_2PC, edgecolor="white")
    b6 = ax2.bar(
        x - 0.5 * w, o_2pc_oh, w, yerr=o_2pc_oh_sd, error_kw=ERR_KW,
        label="Ours 2PC (mean ± SD)", color=C_OURS_2PC, edgecolor="white",
    )
    b7 = ax2.bar(x + 0.5 * w, p_sub_oh, w, label="Paper Subset", color=C_PAPER_SUB, edgecolor="white")
    b8 = ax2.bar(
        x + 1.5 * w, o_sub_oh, w, yerr=o_sub_oh_sd, error_kw=ERR_KW,
        label="Ours Subset (mean ± SD)", color=C_OURS_SUB, edgecolor="white",
    )

    for bar in b5:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.8, f"{h:.0f}%",
                 ha="center", va="bottom", fontsize=8.2, color="#333333")
    for bar, sd in zip(b6, o_2pc_oh_sd):
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + sd + 1.8, f"{h:.1f}%",
                 ha="center", va="bottom", fontsize=8.2, color="#1F5A96", fontweight="bold")
    for bar in b7:
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + 1.8, f"{h:.0f}%",
                 ha="center", va="bottom", fontsize=8.2, color="#7A4B1E")
    for bar, sd in zip(b8, o_sub_oh_sd):
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + sd + 1.8, f"{h:.1f}%",
                 ha="center", va="bottom", fontsize=8.2, color="#9A3F10", fontweight="bold")

    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, fontsize=10.5)
    ax2.set_ylabel("Max Switch Flow-Table Overhead (%)")
    ax2.set_ylim(0, 128)
    ax2.set_title("(b) Peak Flow-Table Overhead (10 Seeds, Mean ± SD)")
    ax2.legend(ncol=2, loc="upper right", fontsize=8.3)

    fig.suptitle("SIGCOMM 2012 Table 2 Reproduction: Fat Tree × Routing (Error Bars = ±1 SD)",
                 fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig1_table2_reproduction.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}  (fig1 paper SDs: 2pc={len(std_2pc)}, subset={len(std_sub)})")
    return True


def plot_fig2_mininet_matrix(results_dir: Path, out_dir: Path) -> bool:
    """Fig 2: Mininet + OVS validation matrix (Ops breakdown, Rule-Seconds ± SD, Violations)."""
    path = results_dir / "mininet_summary.csv"
    if not path.exists():
        print(f"[skip] {path} not found")
        return False

    df = pd.read_csv(path)
    jstats = _collect_mininet_matrix_stats(results_dir)

    ops_col = _pick_col(
        df,
        ["ops_total", "measured_ops_total", "total_msgs", "total_messages",
         "flowmod_msgs", "flowmods", "messages", "msgs_total", "ops_per_update", "ops"],
        [("ops", "tot"), ("flowmod",), ("total", "msg")],
    )
    cln_col = _pick_col(
        df,
        ["cleanup_msgs", "cleanup_messages", "cleanup_ops", "cleanup_flowmods", "cleanup_msgs_per_update"],
        [("cleanup", "msg"), ("cleanup", "op")],
    )
    ers_col = _pick_col(
        df,
        ["extra_rule_seconds", "rule_seconds"],
        [("rule", "sec")],
    )

    scenarios = ["hosts", "routes", "both"]
    s_labels = ["Hosts", "Routes", "Both"]
    configs = [
        ("2pc", "delete", "2PC / delete", C_DELETE),
        ("2pc", "batch", "2PC / batch", C_BATCH),
        ("2pc", "idle", "2PC / idle (T=D=2s)", C_IDLE),
        ("subset", "delete", "Subset / delete", C_SUBSET),
        ("naive", "delete", "Naive (baseline)", C_NAIVE),
    ]

    x = np.arange(len(scenarios))
    w = 0.16
    offsets = (np.arange(len(configs)) - (len(configs) - 1) / 2) * w

    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(15.4, 4.7))

    for idx, (strat, clean, label, color) in enumerate(configs):
        sub = df[(df["strategy"] == strat) & (df["cleanup"] == clean)].set_index("scenario")

        ops_tot, ops_cln, ops_sd = [], [], []
        ers, ers_sd, viols = [], [], []

        for s in scenarios:
            st = jstats.get((s, strat, clean), {})
            in_sub = s in sub.index

            if in_sub and ops_col is not None:
                tot_v = float(sub.loc[s, ops_col])
            else:
                tot_v = st.get("msg_sum_mean", st.get("ops_tot_mean", 0.0))

            if st:
                d_msg = abs(st["msg_sum_mean"] - tot_v)
                d_ops = abs(st["ops_tot_mean"] - tot_v)
                sd_ops = st["msg_sum_std"] if d_msg <= d_ops else st["ops_tot_std"]
            else:
                sd_ops = 0.0

            if in_sub and cln_col is not None:
                cln_v = float(sub.loc[s, cln_col])
            else:
                cln_v = st.get("cln_mean", 0.0)

            if in_sub and ers_col is not None:
                ers_v = float(sub.loc[s, ers_col])
            else:
                ers_v = st.get("ers_mean", 0.0)
            sd_ers = st.get("ers_std", 0.0)

            if in_sub:
                v_sum = 0
                for vc in ("mixed", "truncated", "unexpected_drop"):
                    if vc in sub.columns:
                        v_sum += int(sub.loc[s, vc])
            else:
                v_sum = 0

            ops_tot.append(tot_v)
            ops_cln.append(cln_v)
            ops_sd.append(sd_ops)
            ers.append(ers_v)
            ers_sd.append(sd_ers)
            viols.append(v_sum)

        ops_non = [max(0.0, t - c) for t, c in zip(ops_tot, ops_cln)]
        pos = x + offsets[idx]

        # (a) Ops breakdown + error bars on total FlowMods
        ax1.bar(pos, ops_non, w, color=color, edgecolor="white", label=label)
        ax1.bar(pos, ops_cln, w, bottom=ops_non, color=color, alpha=0.45,
                edgecolor="white", hatch="///")
        ax1.errorbar(pos, ops_tot, yerr=ops_sd, fmt="none", **ERR_KW)

        # (b) Extra rule-seconds + error bars
        bars_b = ax2.bar(pos, ers, w, yerr=ers_sd, error_kw=ERR_KW,
                         color=color, edgecolor="white", label=label)
        for bar, val, sd in zip(bars_b, ers, ers_sd):
            if val > 20:
                ax2.text(bar.get_x() + bar.get_width() / 2, val + sd + 35, f"{val:.0f}",
                         ha="center", va="bottom", fontsize=7.6, rotation=90)

        # (c) Violations (3-seed sum)
        bars_c = ax3.bar(pos, viols, w, color=color, edgecolor="white", label=label)
        for bar, v in zip(bars_c, viols):
            if v > 0:
                ax3.text(bar.get_x() + bar.get_width() / 2, v + 5, str(v),
                         ha="center", va="bottom", fontsize=8.8, fontweight="bold", color="#992222")

    ax1.set_xticks(x)
    ax1.set_xticklabels(s_labels, fontsize=10.5)
    ax1.set_ylabel("FlowMod Messages / Update")
    ax1.set_ylim(0, 2400)
    ax1.set_title("(a) Ops Breakdown (Hatched = Cleanup, ±1 SD)")
    ax1.legend(loc="upper right", fontsize=8.1)

    ax2.set_xticks(x)
    ax2.set_xticklabels(s_labels, fontsize=10.5)
    ax2.set_ylabel("Extra Rule-Seconds (Rules × s)")
    ax2.set_ylim(0, 2520)
    ax2.set_title("(b) Integrated Rule-Table Overhead (±1 SD)")

    ax3.set_xticks(x)
    ax3.set_xticklabels(s_labels, fontsize=10.5)
    ax3.set_ylabel("Consistency Violations (Packets, 3-Seed Sum)")
    ax3.set_ylim(0, 265)
    ax3.set_title("(c) Per-Packet Consistency Violations")
    ax3.text(
        0.04, 0.92,
        "All 2PC & Subset runs:\n0 violations across 477k probes",
        transform=ax3.transAxes, fontsize=8.6, va="top",
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#E8F8F5", edgecolor="#16A085"),
    )

    fig.suptitle("Mininet + OVS Validation Matrix (dev-scale, 3 Seeds per Config, Error Bars = ±1 SD)",
                 fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig2_mininet_matrix.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}  (ops_col={ops_col}, cln_col={cln_col}, json_groups={len(jstats)})")
    return True


def plot_fig3_arm_and_counter(results_dir: Path, out_dir: Path) -> bool:
    """Fig 3: Soft-timeout arm timing vs. counter-based cleanup with 5-seed mean +/- SD error bars."""
    arm_path = results_dir / "mininet_arm_summary.csv"
    cnt_path = results_dir / "mininet_counter_summary.csv"
    if not arm_path.exists() or not cnt_path.exists():
        print(f"[skip] {arm_path} or {cnt_path} not found")
        return False

    arm = pd.read_csv(arm_path)
    cnt = pd.read_csv(cnt_path)
    arm_stds = _collect_arm_stds(results_dir)
    cnt_stds = _collect_counter_stds(results_dir)

    arm_ers_col = _pick_col(arm, ["extra_rule_seconds", "rule_seconds"], [("rule", "sec")]) or "extra_rule_seconds"
    cnt_ers_col = _pick_col(cnt, ["extra_rule_seconds", "rule_seconds"], [("rule", "sec")]) or "extra_rule_seconds"

    delays = [0.0, 100.0, 300.0]
    d_labels = ["0 ms", "100 ms", "300 ms"]

    series = [
        ("delete (D=2s)", "arm", ("delete", 2.0), C_DELETE),
        ("idle (D=2s)", "arm", ("idle", 2.0), C_IDLE),
        ("idle_half (D/2=1s)", "arm", ("idle_half", 2.0), C_IDLE_HALF),
        ("idle_ingress (0s)", "arm", ("idle_ingress", 2.0), C_IDLE_ING),
        ("counter (settle 1s)", "cnt", (1.0, 0.0), C_CNT_SETTLE),
        ("counter (guarded 0.5s)", "cnt", (0.0, 0.5), C_CNT_GUARD),
        ("counter (trust)", "cnt", (0.0, 0.0), C_CNT_TRUST),
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.6, 5.4), gridspec_kw={"width_ratios": [1.18, 1.0]})

    # (a) Grouped bars across link delays with ±1 SD error bars
    x = np.arange(len(delays))
    w = 0.115
    offsets = (np.arange(len(series)) - (len(series) - 1) / 2) * w

    for idx, (label, src, key, color) in enumerate(series):
        vals, sds, viols = [], [], []
        for d in delays:
            if src == "arm":
                row = arm[
                    (arm["cleanup"] == key[0])
                    & np.isclose(arm["drain_sec"].astype(float), key[1], atol=1e-3)
                    & np.isclose(arm["link_delay_ms"].astype(float), d, atol=1e-3)
                ]
                sd = arm_stds.get((key[0], round(key[1], 3), round(d, 3)), 0.0)
                df_ref, ers_c = arm, arm_ers_col
            else:
                row = _match_counter_row(cnt, key[0], key[1], d)
                sd = cnt_stds.get((round(key[0], 3), round(key[1], 3), round(d, 3)), 0.0)
                df_ref, ers_c = cnt, cnt_ers_col

            if len(row) == 0:
                vals.append(0.0)
                sds.append(0.0)
                viols.append(0)
            else:
                r = row.iloc[0]
                vals.append(float(r[ers_c]))
                sds.append(sd)
                bv, sv = _get_busy_sparse_viols(r, df_ref)
                viols.append(bv + sv)

        bars = ax1.bar(x + offsets[idx], vals, w, yerr=sds, error_kw=ERR_KW,
                       label=label, color=color, edgecolor="white")
        for bar, viol, sd in zip(bars, viols, sds):
            if viol > 0:
                h = bar.get_height()
                ax1.text(bar.get_x() + bar.get_width() / 2, h + sd + 38, f"✗{viol}",
                         ha="center", va="bottom", fontsize=7.8, fontweight="bold", color="#B02020")

    ax1.set_xticks(x)
    ax1.set_xticklabels(d_labels, fontsize=10.5)
    ax1.set_xlabel("Per-Link One-Way Delay (max 4 hops → up to 1.2 s flight time)")
    ax1.set_ylabel("Extra Rule-Seconds (Rules × s)")
    ax1.set_ylim(0, 2600)
    ax1.set_title("(a) Overhead vs. Link Delay (±1 SD, ✗N = Violations)")
    ax1.legend(ncol=3, loc="upper center", fontsize=8.0)

    # (b) Safety vs. Overhead tradeoff at 300 ms link delay with horizontal ±1 SD error bars
    ax2.axhspan(-0.35, 0.28, color="#E8F8F5", alpha=0.85, zorder=0)
    ax2.axhline(0, color="#16A085", linestyle="--", linewidth=1.0, zorder=1)
    ax2.text(185, 0.06, "No Violations Observed", fontsize=8.4,
             color="#0E6655", fontweight="bold")

    # (label, src, key, color, marker, sz, data_xy_or_None, offset_pts_or_None, ha)
    # Safe-region labels are all placed cleanly ABOVE y=0 in data coords so nothing hits X-axis ticks.
    pts = [
        ("delete (D=0s)",          "arm", ("delete", 0.0),       C_DELETE,     "s",  80, None,           (10,  6), "left"),
        ("delete (D=0.5s)",        "arm", ("delete", 0.5),       C_DELETE,     "s",  80, None,           (10, -8), "left"),
        ("idle_ingress (0s)",      "arm", ("idle_ingress", 2.0), C_IDLE_ING,   "v",  85, None,           (10, -2), "left"),
        ("idle_half (D=1s)",       "arm", ("idle_half", 1.0),    C_IDLE_HALF,  "^",  85, None,           (10, -2), "left"),
        ("counter (trust)",        "cnt", (0.0, 0.0),            C_CNT_TRUST,  "o",  85, None,           (10, -2), "left"),
        ("delete (D=1s)",          "arm", ("delete", 1.0),       C_DELETE,     "s",  80, (1020,  7.5),   None,     "right"),
        ("idle_half (D=2s)",       "arm", ("idle_half", 2.0),    C_IDLE_HALF,  "^",  85, (1140, 22.0),   None,     "center"),
        ("counter (guarded 0.5s)", "cnt", (0.0, 0.5),            C_CNT_GUARD,  "*", 210, (1430, 80.0),   None,     "center"),
        ("counter (settle 1s)",    "cnt", (1.0, 0.0),            C_CNT_SETTLE, "P",  95, (1540, 10.0),   None,     "center"),
        ("delete (D=2s)",          "arm", ("delete", 2.0),       C_DELETE,     "s",  80, (1840, 24.0),   None,     "right"),
        ("idle (D=2s)",            "arm", ("idle", 2.0),         C_IDLE,       "D",  75, (1970,  4.0),   None,     "center"),
    ]

    for lbl, src, key, color, marker, sz, xy_data, offset, ha in pts:
        if src == "arm":
            row = arm[
                (arm["cleanup"] == key[0])
                & np.isclose(arm["drain_sec"].astype(float), key[1], atol=1e-3)
                & np.isclose(arm["link_delay_ms"].astype(float), 300.0, atol=1e-3)
            ]
            sd_x = arm_stds.get((key[0], round(key[1], 3), 300.0), 0.0)
            df_ref, ers_c = arm, arm_ers_col
        else:
            row = _match_counter_row(cnt, key[0], key[1], 300.0)
            sd_x = cnt_stds.get((round(key[0], 3), round(key[1], 3), 300.0), 0.0)
            df_ref, ers_c = cnt, cnt_ers_col

        if len(row) == 0:
            continue
        r = row.iloc[0]
        ers = float(r[ers_c])
        bv, sv = _get_busy_sparse_viols(r, df_ref)
        tot_v = bv + sv

        if sd_x > 0:
            ax2.errorbar(
                ers, tot_v, xerr=sd_x, fmt="none",
                ecolor=color, elinewidth=1.1, capsize=2.5, alpha=0.85, zorder=2.5,
            )

        ax2.scatter([ers], [tot_v], c=color, marker=marker, s=sz,
                    edgecolors="#1B1B1B", linewidths=0.7, zorder=3)

        if tot_v > 0:
            detail = f"{bv} busy, {sv} sparse" if bv > 0 else f"{sv} sparse"
            text = f"{lbl}\n({detail})"
        else:
            text = lbl

        is_star = (lbl == "counter (guarded 0.5s)")
        arrow_kw = (
            dict(arrowstyle="->", color="#0E6655" if is_star else "#666666",
                 lw=1.1 if is_star else 0.75, shrinkA=2, shrinkB=6)
            if tot_v == 0 else None
        )
        if xy_data is not None:
            ax2.annotate(
                text, (ers, tot_v),
                xytext=xy_data, textcoords="data",
                fontsize=8.2 if is_star else 7.6,
                fontweight="bold" if is_star else "normal",
                color="#0E6655" if is_star else "#222222",
                ha=ha, va="center",
                arrowprops=arrow_kw,
                zorder=4,
            )
        else:
            ax2.annotate(
                text, (ers, tot_v),
                xytext=offset, textcoords="offset points",
                fontsize=7.6, color="#222222",
                ha=ha, va="center",
                zorder=4,
            )

    ax2.set_yscale("symlog", linthresh=1.0)
    ax2.set_ylim(-0.35, 35000)
    ax2.set_xlim(150, 2140)
    ax2.set_xlabel("Extra Rule-Seconds (Mean ± SD, Lower = Less Table Overhead)")
    ax2.set_ylabel("Total Violated Packets (symlog scale, 5 Seeds)")
    ax2.set_title("(b) Safety–Overhead Tradeoff at 300 ms Link Delay")

    fig.suptitle("Soft Timeout Arm Timing vs. Counter-Based Cleanup (2PC Routes, 5 Seeds, ±1 SD)",
                 fontsize=13, fontweight="bold", y=1.01)
    fig.tight_layout()
    out_path = out_dir / "fig3_arm_counter_tradeoff.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}  (arm SD groups: {len(arm_stds)}, counter SD groups: {len(cnt_stds)})")
    return True


def _load_step_timeseries(csv_path: Path, step: int = 1) -> tuple[np.ndarray, np.ndarray] | None:
    if not csv_path.exists():
        return None
    df = pd.read_csv(csv_path)
    if len(df) == 0:
        return None

    step_col = _pick_col(df, ["step", "update", "update_idx", "step_idx"])
    if step_col is not None:
        uniq = sorted(df[step_col].dropna().unique())
        target = step if step in uniq else uniq[0]
        sub = df[df[step_col] == target].copy()
    else:
        sub = df.copy()
    if len(sub) == 0:
        return None

    t_col = _pick_col(sub, ["t_rel", "t_rel_sec", "t_sec", "elapsed_sec", "elapsed", "t", "time_sec", "time"])
    if t_col is None:
        t = np.arange(len(sub), dtype=float) * 0.1
    else:
        t = sub[t_col].to_numpy(dtype=float)
        if len(t) > 0:
            t = t - t[0]  # Always align Update 1 start to t = 0.0 s

    extra_col = _pick_col(sub, ["extra_rules", "extra", "overhead_rules", "delta_rules"])
    if extra_col is not None:
        extra = np.clip(sub[extra_col].to_numpy(dtype=float), 0.0, None)
    else:
        tot_col = _pick_col(sub, ["total_rules", "rules", "total_flows", "flow_count"], [("total", "rule"), ("rule",)])
        base_col = _pick_col(sub, ["baseline_rules", "base_rules", "baseline", "steady_rules"], [("base", "rule")])
        if tot_col is None:
            return None
        tot_arr = sub[tot_col].to_numpy(dtype=float)
        if base_col is not None:
            extra = np.clip(tot_arr - sub[base_col].to_numpy(dtype=float), 0.0, None)
        else:
            extra = np.clip(tot_arr - tot_arr[0], 0.0, None)

    return t, extra


def plot_fig4_timeseries(results_dir: Path, out_dir: Path, seed: int = 0) -> bool:
    """Fig 4: Flow-table extra rules over time (Update 1: C0 -> C1, seed=0)."""
    curves_a = [
        ("2PC / delete", results_dir / "mininet" / f"timeseries_dev_routes_seed{seed}.csv", C_DELETE, "-", 1.8),
        ("2PC / batch", results_dir / "mininet" / f"timeseries_dev_routes_seed{seed}_2pc_batch.csv", C_BATCH, "--", 1.8),
        ("2PC / idle (T=D=2s)", results_dir / "mininet" / f"timeseries_dev_routes_seed{seed}_2pc_idle.csv", C_IDLE, ":", 1.9),
        ("Subset / delete", results_dir / "mininet" / f"timeseries_dev_routes_seed{seed}_subset_delete.csv", C_SUBSET, "-", 2.2),
    ]

    curves_b = [
        ("delete (D=2s) [safe]", results_dir / "mininet_arm" / "delay300" / f"timeseries_dev_routes_seed{seed}.csv", C_DELETE, "-", 1.9),
        ("idle_half (D/2=1s) [0 violations]", results_dir / "mininet_arm" / "delay300" / f"timeseries_dev_routes_seed{seed}_2pc_idle_half.csv", C_IDLE_HALF, "-.", 1.8),
        ("idle_ingress (0s) [unsafe]", results_dir / "mininet_arm" / "delay300" / f"timeseries_dev_routes_seed{seed}_2pc_idle_ingress.csv", C_IDLE_ING, "--", 1.8),
        ("counter (guarded 0.5s) [0 violations]", results_dir / "mininet_counter" / "guarded" / "delay300" / f"timeseries_dev_routes_seed{seed}_2pc_counter.csv", C_CNT_GUARD, "-", 2.3),
        ("counter (trust) [1 viol.]", results_dir / "mininet_counter" / "trust" / "delay300" / f"timeseries_dev_routes_seed{seed}_2pc_counter.csv", C_CNT_TRUST, ":", 1.8),
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.6, 4.6), sharey=True)

    plotted_a = 0
    for label, p, color, ls, lw in curves_a:
        res = _load_step_timeseries(p, step=1)
        if res is None:
            continue
        t, extra = res
        ax1.plot(t, extra, label=label, color=color, linestyle=ls, linewidth=lw)
        if "Subset" in label:
            ax1.fill_between(t, 0, extra, color=color, alpha=0.14)
        plotted_a += 1

    plotted_b = 0
    for label, p, color, ls, lw in curves_b:
        res = _load_step_timeseries(p, step=1)
        if res is None:
            continue
        t, extra = res
        ax2.plot(t, extra, label=label, color=color, linestyle=ls, linewidth=lw)
        if "guarded" in label:
            ax2.fill_between(t, 0, extra, color=color, alpha=0.14)
            peak_idx = int(np.argmax(extra))
            peak_val = float(extra[peak_idx])
            ax2.annotate(
                "ADD_ABOVE\n(+224 shadowed ingress)",
                xy=(float(t[min(peak_idx + 2, len(t) - 1)]), peak_val),
                xytext=(0.45, 1180),
                fontsize=8.2, color="#0E6655", fontweight="bold", ha="center",
                arrowprops=dict(arrowstyle="->", color="#0E6655", lw=1.0),
            )
        plotted_b += 1

    if plotted_a == 0 and plotted_b == 0:
        plt.close(fig)
        print("[skip] no timeseries CSV files found for Fig 4")
        return False

    ax1.set_xlabel("Time Since Update Start (s)")
    ax1.set_ylabel("Extra Flow Rules Across 20 Switches")
    ax1.set_ylim(-30, 1360)
    ax1.set_title(f"(a) 2PC vs. Subset (Routes, 0 ms Delay, seed={seed})")
    ax1.legend(loc="upper right", ncol=2, fontsize=8.1)

    ax2.set_xlabel("Time Since Update Start (s)")
    ax2.set_title(f"(b) 2PC Cleanup Dynamics (Routes, 300 ms Delay, seed={seed})")
    ax2.legend(loc="upper right", fontsize=8.0)

    fig.suptitle("Flow-Table Overhead Over Time (Update 1: C0 → C1)",
                 fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    out_path = out_dir / "fig4_overhead_timeseries.png"
    fig.savefig(out_path)
    plt.close(fig)
    print(f"[saved] {out_path}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Plot SDNFV B01 experiment figures with error bars.")
    parser.add_argument("--results-dir", type=Path, default=Path("results"))
    parser.add_argument("--out-dir", type=Path, default=Path("analysis/figures"))
    parser.add_argument("--seed", type=int, default=0, help="Seed used for Fig 4 time-series.")
    args = parser.parse_args()

    configure_style()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    plot_fig1_table2(args.results_dir, args.out_dir)
    plot_fig2_mininet_matrix(args.results_dir, args.out_dir)
    plot_fig3_arm_and_counter(args.results_dir, args.out_dir)
    plot_fig4_timeseries(args.results_dir, args.out_dir, seed=args.seed)


if __name__ == "__main__":
    main()