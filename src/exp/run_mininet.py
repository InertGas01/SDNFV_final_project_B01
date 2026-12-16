from __future__ import annotations

import argparse
from functools import partial
import json
from pathlib import Path
import subprocess
import sys
import time

from mininet.cli import CLI
from mininet.log import setLogLevel
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController

from src.exp.probe import Sniffer, analyse, expected_hops, select_pairs
from src.model.scenarios import generate_scenario_routes
from src.model.strategy import CLEANUP_MODES, STRATEGIES, build_configs, run_tag, validate
from src.topo.fattree import build_dev_fattree, build_paper_fattree


class ProbeSession:
    """Sends probes between selected host pairs and captures them at every switch."""

    def __init__(self, net, ft, args):
        self.ft = ft
        self.routes = generate_scenario_routes(ft, scenario=args.scenario, seed=args.seed, steps=2)
        self.configs = build_configs(ft, self.routes, args.strategy)
        self.args = args
        self.kinds = select_pairs(self.routes, args.probe_pairs + args.sparse_pairs, args.seed)
        self.pairs = list(self.kinds)
        # select_pairs alternates between pair kinds, so both classes cover every kind.
        self.rates = {
            pair: "busy" if i < args.probe_pairs else "sparse" for i, pair in enumerate(self.pairs)
        }
        self.sniffer = Sniffer(ft)
        self.sniffer.start()
        targets: dict[str, list[str]] = {}
        for pair_id, (src, dst) in enumerate(self.pairs):
            interval = (
                1.0 / args.probe_rate if self.rates[(src, dst)] == "busy" else args.sparse_interval
            )
            targets.setdefault(src, []).append(f"{pair_id}:{ft.host_ip[dst]}:{interval}")
        # Receivers run too (with no targets), so that their UDP port is bound.
        self.procs = [
            net.get(host).popen(
                [sys.executable, "-m", "src.exp.probe", *targets.get(host, [])],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            for host in sorted({h for pair in self.pairs for h in pair})
        ]

    def finish(self, steps: list[dict]) -> dict:
        # Long enough for the last probes to cross the delayed links (at most 4 per path).
        settle = 1.0 + 4 * self.args.link_delay_ms / 1000.0
        time.sleep(settle)
        sent: dict[int, int] = {}
        errors = 0
        outputs = []
        for proc in self.procs:
            proc.stdin.close()
            proc.stdin = None
        for proc in self.procs:
            out, err = proc.communicate(timeout=10)
            outputs.append((out, err))
        for out, err in outputs:
            if not out:
                raise RuntimeError(f"Probe sender failed: {err.decode(errors='ignore')}")
            report = json.loads(out)
            errors += report["send_errors"]
            sent.update({int(k): v for k, v in report["sent"].items()})
        time.sleep(settle)
        self.sniffer.stop()
        expected = [
            {p: expected_hops(self.ft, cfg, p, routes.get(p)) for p in self.pairs}
            for cfg, routes in zip(self.configs, self.routes)
        ]
        result = analyse(
            self.ft, self.pairs, self.kinds, expected, sent, self.sniffer.packets, steps,
            rates=self.rates,
        )
        result["busy_rate_pps"] = self.args.probe_rate
        result["sparse_pairs"] = self.args.sparse_pairs
        result["sparse_interval_sec"] = self.args.sparse_interval
        result["link_delay_ms"] = self.args.link_delay_ms
        result["send_errors"] = errors
        result["capture_drops"] = self.sniffer.kernel_drops
        return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("dev", "paper"), default="dev")
    parser.add_argument("--scenario", choices=("hosts", "routes", "both"), default="routes")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--controller-ip", default="127.0.0.1")
    parser.add_argument("--controller-port", type=int, default=6653)
    parser.add_argument("--datapath", choices=("kernel", "user"), default="kernel")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--cli", action="store_true")
    parser.add_argument("--strategy", choices=STRATEGIES, default="2pc")
    parser.add_argument("--cleanup", choices=CLEANUP_MODES, default="delete")
    parser.add_argument("--results-dir", default="results")
    parser.add_argument("--run-dir", help="directory shared with the controller (SDN_RUN_DIR)")
    parser.add_argument("--probe-pairs", type=int, default=12, help="0 disables the probes")
    parser.add_argument("--probe-rate", type=float, default=100.0, help="packets/s per pair")
    parser.add_argument("--sparse-pairs", type=int, default=0,
                        help="extra probe pairs sending one packet every --sparse-interval")
    parser.add_argument("--sparse-interval", type=float, default=2.0, help="seconds")
    parser.add_argument("--link-delay-ms", type=float, default=0.0,
                        help="one-way delay of every switch-to-switch link")
    args = parser.parse_args()
    validate(args.strategy, args.cleanup)
    probing = args.probe_pairs + args.sparse_pairs > 0 and args.run_dir is not None
    run_dir = Path(args.run_dir) if args.run_dir else None

    tag = run_tag(args.scale, args.scenario, args.seed, args.strategy, args.cleanup)
    result_path = Path(args.results_dir) / f"mininet_verify_{tag}.json"
    if result_path.exists():
        result_path.unlink()

    setLogLevel("info")
    ft = build_paper_fattree() if args.scale == "paper" else build_dev_fattree()
    topo = ft.to_mininet_topo(link_delay_ms=args.link_delay_ms)

    switch_cls = partial(OVSSwitch, protocols="OpenFlow13", datapath=args.datapath)
    controller = RemoteController("c0", ip=args.controller_ip, port=args.controller_port)

    net = Mininet(
        topo=topo,
        switch=switch_cls,
        controller=controller,
        autoStaticArp=True,
        autoSetMacs=False,
    )

    net.start()
    try:
        if args.cli:
            CLI(net)
            return

        deadline = time.time() + args.timeout
        session = None
        if run_dir is not None:
            while not (run_dir / "c0_ready").exists():
                if time.time() > deadline:
                    raise TimeoutError("Controller did not finish installing C0")
                time.sleep(0.1)
            if probing:
                session = ProbeSession(net, ft, args)
                time.sleep(1.0)
            (run_dir / "probe_ready").touch()

        deadline = time.time() + args.timeout
        while not result_path.exists():
            if time.time() > deadline:
                raise TimeoutError(f"Timed out waiting for controller output: {result_path}")
            time.sleep(0.2)

        report = json.loads(result_path.read_text(encoding="utf-8"))
        if session is not None:
            report["consistency"] = session.finish(report["steps"])
            result_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("=== Cross-Validation Result ===")
        print(json.dumps(report, indent=2))
    finally:
        net.stop()


if __name__ == "__main__":
    main()