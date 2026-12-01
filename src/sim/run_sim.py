from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import statistics

from src.model.scenarios import generate_scenario_routes
from src.model.strategy import build_configs, build_plan
from src.sim.metrics import simulate_update
from src.topo.fattree import FatTreeTopology, build_dev_fattree, build_paper_fattree


def _mean_std(values: list[float]) -> tuple[float, float]:
    mean_v = statistics.mean(values)
    std_v = statistics.stdev(values) if len(values) > 1 else 0.0
    return mean_v, std_v


def run_scale(
    scale_name: str,
    topo: FatTreeTopology,
    seeds: int,
    strategy: str = "2pc",
) -> tuple[list[dict], list[dict]]:
    raw_rows: list[dict] = []
    summary_rows: list[dict] = []

    for scenario in ("hosts", "routes", "both"):
        sum_install_list: list[float] = []
        avg_install_list: list[float] = []
        sum_total_list: list[float] = []
        avg_total_list: list[float] = []
        max_oh_list: list[float] = []

        for seed in range(seeds):
            route_seq = generate_scenario_routes(topo, scenario=scenario, seed=seed, steps=2)
            configs = build_configs(topo, route_seq, strategy)

            step_results = []
            for step_idx in range(len(configs) - 1):
                plan = build_plan(configs, step_idx, strategy)
                res = simulate_update(configs[step_idx], configs[step_idx + 1], plan)
                if not res.final_matches_target:
                    raise RuntimeError(f"Final state mismatch on {scale_name}/{scenario}/seed={seed}")
                step_results.append(res)

            ops_install_sum = sum(r.ops_install for r in step_results)
            ops_total_sum = sum(r.ops_total for r in step_results)
            ops_install_avg = ops_install_sum / len(step_results)
            ops_total_avg = ops_total_sum / len(step_results)
            max_oh = max(r.max_overhead for r in step_results)

            sum_install_list.append(float(ops_install_sum))
            avg_install_list.append(float(ops_install_avg))
            sum_total_list.append(float(ops_total_sum))
            avg_total_list.append(float(ops_total_avg))
            max_oh_list.append(max_oh)

            raw_rows.append(
                {
                    "scale": scale_name,
                    "switches": len(topo.switches),
                    "hosts": len(topo.hosts),
                    "strategy": strategy,
                    "scenario": scenario,
                    "seed": seed,
                    "ops_install_sum": ops_install_sum,
                    "ops_install_avg": round(ops_install_avg, 2),
                    "ops_total_sum": ops_total_sum,
                    "ops_total_avg": round(ops_total_avg, 2),
                    "max_overhead_pct": round(max_oh * 100.0, 2),
                }
            )

        inst_sum_m, inst_sum_s = _mean_std(sum_install_list)
        inst_avg_m, inst_avg_s = _mean_std(avg_install_list)
        tot_sum_m, tot_sum_s = _mean_std(sum_total_list)
        tot_avg_m, tot_avg_s = _mean_std(avg_total_list)
        oh_m, oh_s = _mean_std([x * 100.0 for x in max_oh_list])

        summary_rows.append(
            {
                "scale": scale_name,
                "strategy": strategy,
                "scenario": scenario,
                "seeds": seeds,
                "ops_install_sum_mean": round(inst_sum_m, 1),
                "ops_install_sum_std": round(inst_sum_s, 1),
                "ops_install_avg_mean": round(inst_avg_m, 1),
                "ops_install_avg_std": round(inst_avg_s, 1),
                "ops_total_sum_mean": round(tot_sum_m, 1),
                "ops_total_sum_std": round(tot_sum_s, 1),
                "ops_total_avg_mean": round(tot_avg_m, 1),
                "ops_total_avg_std": round(tot_avg_s, 1),
                "max_overhead_pct_mean": round(oh_m, 2),
                "max_overhead_pct_std": round(oh_s, 2),
            }
        )

    return raw_rows, summary_rows


# Table 2 of the paper, Routing / Fat Tree.
PAPER_TABLE2 = {
    "hosts": {"2pc_ops": 239830, "2pc_oh": 92, "subset_ops": 119003, "subset_oh": 20},
    "routes": {"2pc_ops": 266234, "2pc_oh": 100, "subset_ops": 123929, "subset_oh": 10},
    "both": {"2pc_ops": 239830, "2pc_oh": 92, "subset_ops": 142379, "subset_oh": 20},
}


def write_table2(summary: list[dict], path: Path) -> None:
    """Subset vs 2PC. Ops = install + modify + delete, averaged per update."""
    by_key = {(r["scale"], r["scenario"], r["strategy"]): r for r in summary}
    rows = []
    for (scale, scenario, strategy), sub in by_key.items():
        base = by_key.get((scale, scenario, "2pc"))
        if strategy != "subset" or base is None:
            continue
        row = {
            "scale": scale,
            "scenario": scenario,
            "2pc_ops": base["ops_total_avg_mean"],
            "2pc_max_overhead_pct": base["max_overhead_pct_mean"],
            "subset_ops": sub["ops_total_avg_mean"],
            "subset_ops_pct": round(100 * sub["ops_total_avg_mean"] / base["ops_total_avg_mean"], 1),
            "subset_install_ops_pct": round(
                100 * sub["ops_install_avg_mean"] / base["ops_install_avg_mean"], 1
            ),
            "subset_max_overhead_pct": sub["max_overhead_pct_mean"],
        }
        if scale == "paper":
            ref = PAPER_TABLE2[scenario]
            row["paper_2pc_ops"] = ref["2pc_ops"]
            row["paper_2pc_max_overhead_pct"] = ref["2pc_oh"]
            row["paper_subset_ops"] = ref["subset_ops"]
            row["paper_subset_ops_pct"] = round(100 * ref["subset_ops"] / ref["2pc_ops"], 1)
            row["paper_subset_max_overhead_pct"] = ref["subset_oh"]
        rows.append(row)
    if rows:
        path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("dev", "paper", "all"), default="all")
    parser.add_argument("--seeds", type=int, default=10)
    parser.add_argument("--strategy", choices=("2pc", "subset", "all"), default="2pc")
    parser.add_argument("--out-dir", default="results")
    args = parser.parse_args()

    scales: list[tuple[str, FatTreeTopology]] = []
    if args.scale in ("dev", "all"):
        scales.append(("dev", build_dev_fattree()))
    if args.scale in ("paper", "all"):
        scales.append(("paper", build_paper_fattree()))
    strategies = ("2pc", "subset") if args.strategy == "all" else (args.strategy,)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    all_summary: list[dict] = []

    for strategy in strategies:
        raw: list[dict] = []
        summary: list[dict] = []
        for scale_name, topo in scales:
            scale_raw, scale_summary = run_scale(scale_name, topo, args.seeds, strategy)
            raw.extend(scale_raw)
            summary.extend(scale_summary)
        stem = "baseline_2pc" if strategy == "2pc" else strategy
        with (out_dir / f"{stem}.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(raw[0].keys()))
            writer.writeheader()
            writer.writerows(raw)
        with (out_dir / f"{stem}_summary.json").open("w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
        all_summary.extend(summary)
    write_table2(all_summary, out_dir / "table2_comparison.json")

    header = (
        f"{'Scale':<7} {'Strategy':<8} {'Scenario':<8} {'Install(Sum)':>18} "
        f"{'Install(Avg)':>18} {'Total(Avg)':>18} {'Max OH (%)':>15}"
    )
    print(header)
    print("-" * len(header))
    for row in all_summary:
        print(
            f"{row['scale']:<7} {row['strategy']:<8} {row['scenario']:<8} "
            f"{row['ops_install_sum_mean']:>10.0f} ±{row['ops_install_sum_std']:<6.0f} "
            f"{row['ops_install_avg_mean']:>10.0f} ±{row['ops_install_avg_std']:<6.0f} "
            f"{row['ops_total_avg_mean']:>10.0f} ±{row['ops_total_avg_std']:<6.0f} "
            f"{row['max_overhead_pct_mean']:>7.2f} ±{row['max_overhead_pct_std']:<5.2f}"
        )


if __name__ == "__main__":
    main()
