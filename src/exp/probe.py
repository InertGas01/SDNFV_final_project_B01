"""Per-packet consistency probes for the Mininet data plane.

Hosts send UDP packets carrying (magic, pair id, sequence, send time). A packet socket in
the root namespace sees each probe every time a switch emits it, which gives the actual
hop sequence (switch, out_port, VLAN) of every packet. That sequence must be the one of a
single configuration; anything else mixed two configurations or was dropped half-way.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import heapq
import json
import random
import socket
import struct
import sys
import threading
import time

from src.model.config import Config
from src.model.consistency import classify
from src.topo.fattree import FatTreeTopology

MAGIC = b"SDNPROBE"
UDP_PORT = 40000
PAYLOAD = struct.Struct("!8sIId")  # magic, pair id, sequence, send time

ETH_P_ALL = 0x0003
PACKET_OUTGOING = 4
SOL_PACKET = 263
PACKET_AUXDATA = 8
PACKET_STATISTICS = 6
SO_RCVBUFFORCE = 33
TP_STATUS_VLAN_VALID = 1 << 4
AUXDATA = struct.Struct("=IIIHHHH")  # tpacket_auxdata

Pair = tuple[str, str]
Hop = tuple[str, int, "int | None"]  # (switch, out_port, VLAN on the wire)


# ---------------------------------------------------------------- pair selection


def select_pairs(route_seq: list[dict[Pair, list[str]]], limit: int, seed: int) -> dict[Pair, str]:
    """Pick probe pairs, covering every kind of pair the scenario contains."""
    groups: dict[str, list[Pair]] = {"rerouted": [], "removed": [], "added": [], "stable": []}
    for pair in sorted(set().union(*route_seq)):
        paths = [routes.get(pair) for routes in route_seq]
        if any(a is None and b is not None for a, b in zip(paths, paths[1:])):
            groups["added"].append(pair)
        elif None in paths:
            groups["removed"].append(pair)
        elif any(a != b for a, b in zip(paths, paths[1:])):
            groups["rerouted"].append(pair)
        else:
            groups["stable"].append(pair)
    rng = random.Random(seed)
    for members in groups.values():
        rng.shuffle(members)
    chosen: dict[Pair, str] = {}
    while len(chosen) < limit and any(groups.values()):
        for kind, members in groups.items():
            if members and len(chosen) < limit:
                chosen[members.pop()] = kind
    return chosen


def expected_hops(topo: FatTreeTopology, cfg: Config, pair: Pair, path: list[str] | None) -> tuple[Hop, ...]:
    """Hops a probe takes under cfg alone; empty if the pair is not in cfg."""
    if path is None:
        return ()
    src_mac, dst_mac = topo.host_mac[pair[0]], topo.host_mac[pair[1]]
    hops: list[Hop] = []
    vlan: int | None = None
    for sw in path:
        rule = next(
            r
            for r in cfg[sw]
            if r.eth_src == src_mac and r.eth_dst == dst_mac and r.match_vlan == vlan
        )
        if rule.set_vlan is not None:
            vlan = rule.set_vlan
        if rule.pop_vlan:
            vlan = None
        hops.append((sw, rule.out_port, vlan))
    return tuple(hops)


# ---------------------------------------------------------------- capture


@dataclass
class PacketRecord:
    sent_at: float
    entered: bool = False
    hops: list[Hop] = field(default_factory=list)  # in capture order, see order_hops


class Sniffer:
    """Records every probe emission of every switch. Needs root, in the switches' netns."""

    def __init__(self, topo: FatTreeTopology):
        self.topo = topo
        self.packets: dict[tuple[int, int], PacketRecord] = {}
        self.kernel_drops = 0
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        self._sock.setsockopt(SOL_PACKET, PACKET_AUXDATA, 1)
        self._sock.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, 64 * 1024 * 1024)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        stats = self._sock.getsockopt(SOL_PACKET, PACKET_STATISTICS, 8)
        self.kernel_drops = struct.unpack("=II", stats)[1]
        self._sock.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                data, anc, _, addr = self._sock.recvmsg(2048, 256)
            except socket.timeout:
                continue
            at = data.find(MAGIC, 42)
            if at < 0 or len(data) < at + PAYLOAD.size:
                continue
            switch, sep, port = addr[0].rpartition("-eth")
            if not sep or switch not in self.topo.ports:
                continue
            _, pair_id, seq, sent_at = PAYLOAD.unpack_from(data, at)
            record = self.packets.setdefault((pair_id, seq), PacketRecord(sent_at))
            if addr[2] != PACKET_OUTGOING:
                if self.topo.port_types[switch].get(int(port)) == "ingress":
                    record.entered = True
                continue
            record.hops.append((switch, int(port), self._vlan(data, anc)))

    @staticmethod
    def _vlan(data: bytes, anc) -> int | None:
        if data[12:14] == b"\x81\x00":
            return struct.unpack_from("!H", data, 14)[0] & 0x0FFF
        for level, kind, payload in anc:
            if level == SOL_PACKET and kind == PACKET_AUXDATA and len(payload) >= AUXDATA.size:
                status, _, _, _, _, tci, _ = AUXDATA.unpack_from(payload)
                if status & TP_STATUS_VLAN_VALID:
                    return tci & 0x0FFF
        return None


# ---------------------------------------------------------------- analysis


def order_hops(topo: FatTreeTopology, src: str, hops: list[Hop]) -> tuple[Hop, ...]:
    """Order captured emissions along the links they travelled.

    Capture order is not reliable: emissions of different switches are queued on different
    CPUs. Links are point-to-point, so (switch, out_port) fixes the next switch. Emissions
    that do not fit on the chain are appended, which makes the packet count as mixed.
    """
    remaining = list(hops)
    ordered: list[Hop] = []
    switch: str | None = topo.host_to_edge[src]
    while remaining:
        hop = next((h for h in remaining if h[0] == switch), None)
        if hop is None:
            return (*ordered, *remaining)
        remaining.remove(hop)
        ordered.append(hop)
        switch = next((n for n, port in topo.ports[hop[0]].items() if port == hop[1]), None)
    return tuple(ordered)


def analyse(
    topo: FatTreeTopology,
    pairs: list[Pair],
    kinds: dict[Pair, str],
    expected: list[dict[Pair, tuple[Hop, ...]]],
    sent: dict[int, int],
    sniffer_packets: dict[tuple[int, int], PacketRecord],
    steps: list[dict],
    margin: float = 0.2,
    max_examples: int = 5,
    rates: dict[Pair, str] | None = None,
) -> dict:
    """Classify every probe against the configurations that could apply when it was sent.

    expected[i][pair] are the hops under config Ci; steps[i] holds t_start / t_end of the
    update Ci -> C(i+1). rates labels each pair's traffic class ("busy" when absent).
    """
    rates = rates or {}

    def configs_at(t: float) -> set[int]:
        active = set()
        for i in range(len(expected)):
            begin = steps[i - 1]["t_start"] - margin if i > 0 else float("-inf")
            end = steps[i]["t_end"] + margin if i < len(steps) else float("inf")
            if begin <= t <= end:
                active.add(i)
        return active

    totals: Counter[str] = Counter()
    by_kind: dict[str, Counter[str]] = {}
    by_rate: dict[str, Counter[str]] = {}
    by_config: Counter[str] = Counter()
    examples: list[dict] = []
    in_update = 0
    not_captured = 0

    for pair_id, count in sent.items():
        pair = pairs[pair_id]
        for seq in range(count):
            record = sniffer_packets.get((pair_id, seq))
            if record is None or (not record.entered and not record.hops):
                not_captured += 1  # sent by the host, but never seen at any switch port
                continue
            hops = order_hops(topo, pair[0], record.hops)
            active = configs_at(record.sent_at)
            in_update += any(s["t_start"] <= record.sent_at <= s["t_end"] for s in steps)
            traces = {i: (expected[i][pair], bool(expected[i][pair])) for i in active}
            last_port = hops[-1][:2] if hops else None
            delivered = last_port is not None and any(
                e[pair] and e[pair][-1][:2] == last_port for e in expected
            )
            verdict = classify(hops, delivered, set(traces.values()))
            totals[verdict] += 1
            by_kind.setdefault(kinds[pair], Counter())[verdict] += 1
            by_rate.setdefault(rates.get(pair, "busy"), Counter())[verdict] += 1
            if verdict == "consistent":
                for i, trace in traces.items():
                    if trace == (hops, delivered):
                        by_config[f"C{i}" if hops else "not_routed"] += 1
                        break
            elif len(examples) < max_examples:
                examples.append(
                    {
                        "pair": list(pair),
                        "rate": rates.get(pair, "busy"),
                        "seq": seq,
                        "verdict": verdict,
                        "sent_at": record.sent_at,
                        "observed": [list(h) for h in hops],
                        "allowed": {f"C{i}": [list(h) for h in t[0]] for i, t in traces.items()},
                    }
                )

    violations = {k: v for k, v in totals.items() if k != "consistent"}
    return {
        "probe_pairs": dict(Counter(kinds.values())),
        "packets_sent": sum(sent.values()),
        "packets_sent_during_updates": in_update,
        "verdicts": dict(sorted(totals.items())),
        "verdicts_by_pair_kind": {k: dict(sorted(v.items())) for k, v in sorted(by_kind.items())},
        "verdicts_by_rate": {k: dict(sorted(v.items())) for k, v in sorted(by_rate.items())},
        "consistent_by_config": dict(sorted(by_config.items())),
        "not_captured": not_captured,
        "consistent": bool(totals) and not violations and not not_captured,
        "violation_examples": examples,
    }


# ---------------------------------------------------------------- sender (runs in a host)


def send_main(argv: list[str]) -> None:
    """argv: pair_id:dst_ip:interval_sec ... ; runs until stdin closes.

    Every target has its own interval and starts at a random offset within it, so sparse
    pairs are not all in flight at the same moments.
    """
    targets = [(int(p), ip, float(iv)) for p, ip, iv in (a.split(":") for a in argv)]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    # Bound and never read, so incoming probes do not trigger ICMP port-unreachable.
    sock.bind(("", UDP_PORT))
    stop = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), stop.set()), daemon=True).start()
    start = time.time()
    rng = random.Random()
    queue = [(start + rng.uniform(0, iv), i) for i, (_, _, iv) in enumerate(targets)]
    heapq.heapify(queue)
    seq = [0] * len(targets)
    failed = 0
    while not stop.is_set():
        if not queue:  # receiver only: keep the port bound until told to stop
            stop.wait()
            break
        due, i = queue[0]
        delay = due - time.time()
        if delay > 0:
            stop.wait(min(delay, 0.05))
            continue
        pair_id, ip, interval = targets[i]
        try:
            sock.sendto(PAYLOAD.pack(MAGIC, pair_id, seq[i], time.time()), (ip, UDP_PORT))
        except OSError:
            failed += 1
        seq[i] += 1
        # Fall behind gracefully instead of bursting to catch up.
        heapq.heapreplace(queue, (max(due + interval, time.time()), i))
    print(json.dumps({"sent": {str(t[0]): n for t, n in zip(targets, seq)}, "send_errors": failed}))


if __name__ == "__main__":
    send_main(sys.argv[1:])
