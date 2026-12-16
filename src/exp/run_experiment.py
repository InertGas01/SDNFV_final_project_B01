"""Run controller + Mininet + probes for one experiment (inside the container, as root)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from src.model.strategy import CLEANUP_MODES, STRATEGIES, run_tag, validate


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("dev", "paper"), default="dev")
    parser.add_argument("--scenario", choices=("hosts", "routes", "both"), default="routes")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--strategy", choices=STRATEGIES, default="2pc")
    parser.add_argument("--cleanup", choices=CLEANUP_MODES, default="delete")
    parser.add_argument("--idle-timeout", type=int, default=2, help="seconds, for --cleanup idle*")
    parser.add_argument("--drain", type=float, default=2.0,
                        help="seconds; idle_half arms after half of it, idle_ingress ignores it,"
                             " counter waits at most this long")
    parser.add_argument("--counter-settle", type=float, default=0.0,
                        help="counter: seconds after the ingress flip before counters are trusted")
    parser.add_argument("--counter-guard", type=float, default=0.5,
                        help="counter: release a pair this long after its old egress count"
                             " reached its old ingress count")
    parser.add_argument("--counter-poll", type=float, default=0.1,
                        help="counter: seconds between per-rule counter reads")
    parser.add_argument("--poll-interval", type=float, default=0.1, help="seconds, 0 disables")
    parser.add_argument("--switch-gap", type=float, default=0.0,
                        help="pause between switches; widens the naive race window")
    parser.add_argument("--probe-pairs", type=int, default=12)
    parser.add_argument("--probe-rate", type=float, default=100.0)
    parser.add_argument("--sparse-pairs", type=int, default=0,
                        help="extra probe pairs sending one packet every --sparse-interval")
    parser.add_argument("--sparse-interval", type=float, default=2.0, help="seconds")
    parser.add_argument("--link-delay-ms", type=float, default=0.0,
                        help="one-way delay of every switch-to-switch link")
    parser.add_argument("--datapath", choices=("kernel", "user"), default="user")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--results-dir", default="results")
    args = parser.parse_args()
    validate(args.strategy, args.cleanup)

    results_dir = Path(args.results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    tag = run_tag(args.scale, args.scenario, args.seed, args.strategy, args.cleanup)
    log_path = Path(tempfile.gettempdir()) / f"controller_{tag}.log"
    run_dir = tempfile.mkdtemp(prefix="sdnfv-run-")
    # A stale result would look like a finished run.
    (results_dir / f"mininet_verify_{tag}.json").unlink(missing_ok=True)

    env = {
        **os.environ,
        "PYTHONPATH": ".",
        "SDN_SCALE": args.scale,
        "SDN_SCENARIO": args.scenario,
        "SDN_SEED": str(args.seed),
        "SDN_STRATEGY": args.strategy,
        "SDN_CLEANUP": args.cleanup,
        "SDN_IDLE_TIMEOUT": str(args.idle_timeout),
        "SDN_DRAIN_SEC": str(args.drain),
        "SDN_POLL_INTERVAL": str(args.poll_interval),
        "SDN_COUNTER_SETTLE_SEC": str(args.counter_settle),
        "SDN_COUNTER_POLL_SEC": str(args.counter_poll),
        "SDN_COUNTER_GUARD_SEC": str(args.counter_guard),
        "SDN_SWITCH_GAP_SEC": str(args.switch_gap),
        "SDN_RESULTS_DIR": str(results_dir),
        "SDN_RUN_DIR": run_dir,
    }
    with log_path.open("w") as log:
        controller = subprocess.Popen(
            [sys.executable, "-m", "src.ctrl.run_controller"],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            mininet = subprocess.run(
                [
                    sys.executable, "-m", "src.exp.run_mininet",
                    "--scale", args.scale, "--scenario", args.scenario, "--seed", str(args.seed),
                    "--strategy", args.strategy, "--cleanup", args.cleanup,
                    "--results-dir", str(results_dir), "--run-dir", run_dir,
                    "--probe-pairs", str(args.probe_pairs), "--probe-rate", str(args.probe_rate),
                    "--sparse-pairs", str(args.sparse_pairs),
                    "--sparse-interval", str(args.sparse_interval),
                    "--link-delay-ms", str(args.link_delay_ms),
                    "--datapath", args.datapath, "--timeout", str(args.timeout),
                ],
                env=env,
            )
        finally:
            controller.terminate()
            try:
                controller.wait(timeout=10)
            except subprocess.TimeoutExpired:
                controller.kill()
            shutil.rmtree(run_dir, ignore_errors=True)
    if mininet.returncode != 0:
        print(f"Run failed; controller log: {log_path}", file=sys.stderr)
        print(log_path.read_text()[-3000:], file=sys.stderr)
    sys.exit(mininet.returncode)


if __name__ == "__main__":
    main()
