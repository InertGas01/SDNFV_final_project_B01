"""Exhaustive model-level per-packet consistency check over scenarios, seeds and strategies."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from src.model.consistency import check_update
from src.model.scenarios import generate_scenario_routes
from src.model.strategy import build_configs, build_plan
from src.topo.fattree import build_dev_fattree, build_paper_fattree

COMBOS = (
    ("2pc", "delete"),
    ("2pc", "batch"),
    ("2pc", "idle"),
    ("2pc", "idle_half"),
    ("2pc", "idle_ingress"),
    ("2pc", "counter"),
    ("subset", "delete"),
    ("subset", "idle"),
    ("subset", "idle_half"),
    ("subset", "idle_ingress"),
    ("subset", "counter"),
    ("naive", "delete"),
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("dev", "paper"), default="dev")
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--out-dir", default="results")
    parser.add_argument(
        "--lifetime", type=float, default=0.0,
        help="longest packet lifetime as a fraction of the drain D (0: any drain suffices)",
    )
    args = parser.parse_args()
    topo = build_paper_fattree() if args.scale == "paper" else build_dev_fattree()

    rows = []
    for scenario in ("hosts", "routes", "both"):
        for strategy, cleanup in COMBOS:
            pairs = traces = 0
            kinds: Counter[str] = Counter()
            for seed in range(args.seeds):
                seq = generate_scenario_routes(topo, scenario=scenario, seed=seed, steps=2)
                configs = build_configs(topo, seq, strategy)
                for step in range(len(configs) - 1):
                    plan = build_plan(configs, step, strategy, cleanup, seed=seed)
                    res = check_update(
                        topo, configs[step], configs[step + 1], plan, lifetime=args.lifetime
                    )
                    pairs += res.pairs_checked
                    traces += res.traces_checked
                    kinds.update(v.kind for v in res.violations)
            row = {
                "scale": args.scale,
                "scenario": scenario,
                "strategy": strategy,
                "cleanup": cleanup,
                "seeds": args.seeds,
                "lifetime": args.lifetime,
                "pair_updates_checked": pairs,
                "traces_checked": traces,
                "violations": dict(sorted(kinds.items())),
                "consistent": not kinds,
            }
            rows.append(row)
            print(
                f"{scenario:<7} {strategy:<7} {cleanup:<12} pairs={pairs:<8} traces={traces:<8} "
                f"violations={dict(kinds) or 0}",
                flush=True,
            )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = f"_lifetime{args.lifetime:g}" if args.lifetime else ""
    out = out_dir / f"consistency_model_{args.scale}{suffix}.json"
    out.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
