"""Summarise results/mininet/mininet_verify_*.json into one CSV (mean over seeds)."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from statistics import mean


def counter_columns(steps: list[dict]) -> dict:
    rel = [s["counter_release"] for s in steps if s.get("counter_release")]
    timed = [r["release_after_flip_sec"] for r in rel if r["release_after_flip_sec"]]
    if not rel:
        return {"release_median_sec": "", "release_max_sec": "", "fallback_pairs": "",
                "short_old_count_pairs": ""}
    return {
        "release_median_sec": round(mean(t["median"] for t in timed), 2) if timed else "",
        "release_max_sec": round(mean(t["max"] for t in timed), 2) if timed else "",
        "fallback_pairs": round(mean(r["released_by_fallback"] for r in rel), 1),
        # egress > ingress at release: OVS credited old packets to the new ingress rule
        "short_old_count_pairs": round(
            mean(sum(v for k, v in r["excess_at_release"].items() if k != "0") for r in rel), 1
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--in-dir", default="results/mininet")
    parser.add_argument("--out", default="results/mininet_summary.csv")
    args = parser.parse_args()

    groups: dict[tuple, list[dict]] = defaultdict(list)
    for path in sorted(Path(args.in_dir).rglob("mininet_verify_*.json")):
        r = json.loads(path.read_text(encoding="utf-8"))
        delay = r.get("consistency", {}).get("link_delay_ms", 0.0)
        settle, guard = r.get("counter_settle_sec"), r.get("counter_guard_sec")
        key = (r["scale"], r["scenario"], r["strategy"], r["cleanup"], r["drain_sec"], delay,
               "" if settle is None else settle, "" if guard is None else guard)
        groups[key].append(r)

    rows = []
    for (scale, scenario, strategy, cleanup, drain, delay, settle, guard), runs in sorted(
        groups.items()
    ):
        steps = [s for r in runs for s in r["steps"]]
        probes = [r["consistency"] for r in runs if "consistency" in r]
        verdicts: dict[str, int] = defaultdict(int)
        by_rate: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for p in probes:
            for k, v in p["verdicts"].items():
                verdicts[k] += v
            # Results from before the sparse probes only have busy pairs.
            for rate, counts in p.get("verdicts_by_rate", {"busy": p["verdicts"]}).items():
                for k, v in counts.items():
                    by_rate[rate][k] += v

        def violations(rate: str) -> int:
            return sum(v for k, v in by_rate[rate].items() if k != "consistent")

        rows.append(
            {
                "scale": scale,
                "scenario": scenario,
                "strategy": strategy,
                "cleanup": cleanup,
                "drain_sec": drain,
                "link_delay_ms": delay,
                "counter_settle_sec": settle,
                "counter_guard_sec": guard,
                "runs": len(runs),
                "runs_exact_match": sum(r["all_exact_match"] for r in runs),
                "runs_consistent": sum(p["consistent"] for p in probes),
                "probes": sum(p["packets_sent"] for p in probes),
                "probes_during_updates": sum(p["packets_sent_during_updates"] for p in probes),
                "mixed": verdicts["mixed"],
                "truncated": verdicts["truncated"],
                "unexpected_drop": verdicts["unexpected_drop"],
                "not_captured": sum(p["not_captured"] for p in probes),
                "busy_probes": sum(by_rate["busy"].values()),
                "busy_violations": violations("busy"),
                "sparse_probes": sum(by_rate["sparse"].values()),
                "sparse_violations": violations("sparse"),
                "ops_per_update": round(mean(s["measured_ops_total"] for s in steps), 1),
                "cleanup_msgs_per_update": round(mean(s["cleanup_messages"] for s in steps), 1),
                "max_overhead_pct": round(mean(s["measured_max_overhead_pct"] for s in steps), 1),
                "extra_rule_seconds": round(mean(s["extra_rule_seconds"] for s in steps), 1),
                "update_sec": round(mean(s["duration_sec"] for s in steps), 2),
                # From the ingress flip until the old rules are gone.
                "old_rules_sec": round(
                    mean(sum(list(s["phase_sec"].values())[2:]) for s in steps), 2
                ),
                # counter: when the median / last counted pair was released after the flip,
                # and how many pairs per update had to wait for the drain instead
                **counter_columns(steps),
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
