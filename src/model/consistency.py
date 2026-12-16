"""Exhaustive per-packet consistency check on an UpdatePlan (no network needed).

For every host pair, explore each behaviour a packet may see while the plan runs:
 * inside a phase, switches apply their own FlowMods in order, but independently of
   each other, so a switch may be at any prefix of its ops;
 * a Barrier ends each phase, so later phases see earlier ones completed;
 * while in flight, a packet may see later phases, but only up to the next drain that
   outlasts it: a drain of f * D stops packets only if f >= lifetime, the longest time a
   packet stays in the network as a fraction of D (by default any drain is long enough).

A packet is consistent iff the exact rules it hits are those of the old configuration
alone or of the new configuration alone.
"""
from __future__ import annotations

from dataclasses import dataclass

from src.model.config import Config, Rule
from src.model.update import UpdatePlan
from src.topo.fattree import FatTreeTopology

MAX_HOPS = 16
Trace = tuple[tuple[Rule, ...], str]  # (rules hit, "delivered" | "dropped" | "loop")


@dataclass
class PairViolation:
    src: str
    dst: str
    kind: str  # mixed | truncated | unexpected_drop
    path: list[str]
    outcome: str


@dataclass
class ConsistencyResult:
    pairs_checked: int
    traces_checked: int
    violations: list[PairViolation]

    @property
    def consistent(self) -> bool:
        return not self.violations


def classify(hops: tuple, delivered: bool, allowed: set[tuple[tuple, bool]]) -> str:
    """Shared by the model check and the packet capture check.

    allowed holds (hops, delivered) of each permitted configuration; a pair that is absent
    from a configuration is ((), False).
    """
    if (hops, delivered) in allowed:
        return "consistent"
    if not delivered and any(full[: len(hops)] == hops for full, _ in allowed):
        return "truncated" if hops else "unexpected_drop"
    return "mixed"


def _expand(plan: UpdatePlan, old_cfg: Config, lifetime: float = 0.0):
    """-> [(ops as (op_type, rule), drain)], with batches and expiries made explicit.

    drain is True only for drains long enough to empty the network (see the module doc).
    """
    present: dict[str, set[Rule]] = {sw: set(rules) for sw, rules in old_cfg.items()}
    phases: list[tuple[list[tuple[str, Rule]], bool]] = []
    for phase in plan.phases:
        ops: list[tuple[str, Rule]] = []
        for op in phase.ops:
            rules = present.setdefault(op.rule.switch, set())
            if op.op_type == "DELETE_BATCH":
                victims = [r for r in rules if r.match_vlan == op.rule.match_vlan]
                ops.extend(("DELETE", r) for r in victims)
                rules.difference_update(victims)
            elif op.op_type == "ARM":
                continue  # same match and actions: not observable by packets
            elif op.op_type == "DELETE":
                ops.append(("DELETE", op.rule))
                rules.discard(op.rule)
            else:
                ops.append(("SET", op.rule))
                rules.add(op.rule)
        if phase.await_expiry:
            # An armed rule may expire at once (see apply_cleanup_mode).
            ops.extend(("DELETE", o.rule) for o in phase.ops if o.op_type == "ARM")
        drained = phase.drain > 0 and phase.drain >= lifetime
        phases.append((ops, drained))
        if drained:
            phases.append(([], False))  # packets entering now may live into the next phase
    return phases


def check_update(
    topo: FatTreeTopology,
    old_cfg: Config,
    new_cfg: Config,
    plan: UpdatePlan,
    lifetime: float = 0.0,
) -> ConsistencyResult:
    neighbor = {sw: {port: n for n, port in ports.items()} for sw, ports in topo.ports.items()}
    mac_to_host = {m: h for h, m in topo.host_mac.items()}

    def index(cfg: Config):
        out: dict[tuple[str, str], dict[str, dict]] = {}
        for sw, rules in cfg.items():
            for r in rules:
                tables = out.setdefault((r.eth_src, r.eth_dst), {})
                tables.setdefault(sw, {})[r.match_key()] = r
        return out

    old_idx, new_idx = index(old_cfg), index(new_cfg)
    phases = _expand(plan, old_cfg, lifetime)
    n_phases = len(phases)
    ops_by_pair: dict[tuple[str, str], dict[str, dict[int, list]]] = {}
    for p, (ops, _) in enumerate(phases):
        for kind, r in ops:
            per_sw = ops_by_pair.setdefault((r.eth_src, r.eth_dst), {})
            per_sw.setdefault(r.switch, {}).setdefault(p, []).append((kind, r))

    window_end = [n_phases - 1] * n_phases
    for p in range(n_phases - 1, -1, -1):
        if phases[p][1]:
            window_end[p] = p
        elif p + 1 < n_phases:
            window_end[p] = window_end[p + 1]

    def lookup(table: dict, in_port: int, vlan: int | None) -> Rule | None:
        for r in table.values():
            if r.match_vlan == vlan and r.in_port in (None, in_port):
                return r
        return None

    violations: list[PairViolation] = []
    traces_checked = 0

    for pair, per_sw_ops in ops_by_pair.items():
        src, dst = mac_to_host[pair[0]], mac_to_host[pair[1]]
        edge = topo.host_to_edge[src]
        entry_port = topo.ports[edge][src]
        states: dict[str, list[list[dict]]] = {}

        def states_of(sw: str) -> list[list[dict]]:
            if sw not in states:
                table = dict(old_idx.get(pair, {}).get(sw, {}))
                per_phase = []
                for p in range(n_phases):
                    prefixes = [dict(table)]
                    for kind, r in per_sw_ops.get(sw, {}).get(p, ()):
                        if kind == "SET":  # ADD_ABOVE too: the new rule hides the old one
                            table[r.match_key()] = r
                        elif table.get(r.match_key()) == r:  # deleting a hidden rule: no-op
                            del table[r.match_key()]
                        prefixes.append(dict(table))
                    per_phase.append(prefixes)
                states[sw] = per_phase
            return states[sw]

        def forward(rule: Rule, vlan: int | None):
            if rule.set_vlan is not None:
                vlan = rule.set_vlan
            if rule.pop_vlan:
                vlan = None
            nxt = neighbor[rule.switch].get(rule.out_port)
            if nxt == dst:
                return None, "delivered", vlan
            if nxt not in topo.ports:
                return None, "dropped", vlan
            return (nxt, topo.ports[nxt][rule.switch]), "", vlan

        def static_trace(idx) -> Trace:
            hops: list[Rule] = []
            sw, port, vlan = edge, entry_port, None
            while len(hops) < MAX_HOPS:
                r = lookup(idx.get(pair, {}).get(sw, {}), port, vlan)
                if r is None:
                    return tuple(hops), "dropped"
                hops.append(r)
                nxt, outcome, vlan = forward(r, vlan)
                if nxt is None:
                    return tuple(hops), outcome
                sw, port = nxt
            return tuple(hops), "loop"

        found: set[Trace] = set()

        def explore(sw, port, vlan, phase, limit, hops) -> None:
            if len(hops) >= MAX_HOPS:
                found.add((hops, "loop"))
                return
            for p in range(phase, limit + 1):
                seen: set[Rule | None] = set()
                for table in states_of(sw)[p]:
                    r = lookup(table, port, vlan)
                    if r in seen:
                        continue
                    seen.add(r)
                    if r is None:
                        found.add((hops, "dropped"))
                        continue
                    nxt, outcome, new_vlan = forward(r, vlan)
                    if nxt is None:
                        found.add(((*hops, r), outcome))
                    else:
                        explore(nxt[0], nxt[1], new_vlan, p, limit, (*hops, r))

        for p in range(n_phases):
            # A packet entering in phase p takes its first lookup in phase p.
            first = states_of(edge)[p]
            for table in first:
                r = lookup(table, entry_port, None)
                if r is None:
                    found.add(((), "dropped"))
                    continue
                nxt, outcome, vlan = forward(r, None)
                if nxt is None:
                    found.add(((r,), outcome))
                else:
                    explore(nxt[0], nxt[1], vlan, p, window_end[p], (r,))

        allowed = {
            (hops, outcome == "delivered")
            for hops, outcome in (static_trace(old_idx), static_trace(new_idx))
        }
        traces_checked += len(found)
        for hops, outcome in found:
            kind = classify(hops, outcome == "delivered", allowed)
            if kind != "consistent":
                violations.append(
                    PairViolation(src, dst, kind, [r.switch for r in hops], outcome)
                )

    return ConsistencyResult(len(ops_by_pair), traces_checked, violations)
