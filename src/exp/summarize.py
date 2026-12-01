"""Summarise results/mininet/mininet_verify_*.json into one CSV (mean over seeds)."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from statistics import mean


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--in-dir", default="results/mininet")
    parser.add_argument("--out", default="results/mininet_summary.csv")
    args = parser.parse_args()

    groups: dict[tuple, list[dict]] = defaultdict(list)
    for path in sorted(Path(args.in_dir).glob("mininet_verify_*.json")):
        r = json.loads(path.read_text(encoding="utf-8"))
        groups[(r["scale"], r["scenario"], r["strategy"], r["cleanup"])].append(r)

    rows = []
    for (scale, scenario, strategy, cleanup), runs in sorted(groups.items()):
        steps = [s for r in runs for s in r["steps"]]
        probes = [r["consistency"] for r in runs if "consistency" in r]
        verdicts: dict[str, int] = defaultdict(int)
        for p in probes:
            for k, v in p["verdicts"].items():
                verdicts[k] += v
        rows.append(
            {
                "scale": scale,
                "scenario": scenario,
                "strategy": strategy,
                "cleanup": cleanup,
                "runs": len(runs),
                "runs_exact_match": sum(r["all_exact_match"] for r in runs),
                "runs_consistent": sum(p["consistent"] for p in probes),
                "probes": sum(p["packets_sent"] for p in probes),
                "probes_during_updates": sum(p["packets_sent_during_updates"] for p in probes),
                "mixed": verdicts["mixed"],
                "truncated": verdicts["truncated"],
                "unexpected_drop": verdicts["unexpected_drop"],
                "not_captured": sum(p["not_captured"] for p in probes),
                "ops_per_update": round(mean(s["measured_ops_total"] for s in steps), 1),
                "cleanup_msgs_per_update": round(mean(s["cleanup_messages"] for s in steps), 1),
                "max_overhead_pct": round(mean(s["measured_max_overhead_pct"] for s in steps), 1),
                "extra_rule_seconds": round(mean(s["extra_rule_seconds"] for s in steps), 1),
                "update_sec": round(mean(s["duration_sec"] for s in steps), 2),
            }
        )
    with Path(args.out).open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    for row in rows:
        print(*row.values(), sep="\t")


if __name__ == "__main__":
    main()
