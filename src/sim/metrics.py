from __future__ import annotations

from dataclasses import dataclass

from src.model.config import Config, Rule
from src.model.update import UpdatePlan


@dataclass
class SimulationResult:
    ops_add: int
    ops_modify: int
    ops_delete: int
    ops_install: int
    ops_total: int
    peak_rules: dict[str, int]
    switch_overheads: dict[str, float]
    max_overhead: float
    final_matches_target: bool
    ops_arm: int = 0


def simulate_update(
    old_cfg: Config,
    new_cfg: Config,
    plan: UpdatePlan,
) -> SimulationResult:
    switches = sorted(set(old_cfg.keys()) | set(new_cfg.keys()))
    # Rules with the same match, lowest priority first (more than one only after ADD_ABOVE).
    tables: dict[str, dict[tuple[int | None, str, str, int | None], list[Rule]]] = {
        sw: {r.match_key(): [r] for r in old_cfg.get(sw, frozenset())}
        for sw in switches
    }
    sizes = {sw: len(tables[sw]) for sw in switches}
    peak_rules: dict[str, int] = dict(sizes)

    ops_add = 0
    ops_modify = 0
    ops_delete = 0
    ops_arm = 0
    armed: list[Rule] = []

    for phase in plan.phases:
        for op in phase.ops:
            sw = op.rule.switch
            mk = op.rule.match_key()
            tbl = tables[sw]

            stack = tbl.setdefault(mk, [])
            before = len(stack)
            if op.op_type in ("ADD", "MODIFY"):  # same match and priority: replaced
                stack[-1:] = [op.rule]
                if op.op_type == "ADD":
                    ops_add += 1
                else:
                    ops_modify += 1
            elif op.op_type == "ADD_ABOVE":
                stack.append(op.rule)
                ops_add += 1
            elif op.op_type == "DELETE":
                if op.rule in stack:
                    stack.remove(op.rule)
                elif stack:
                    stack.pop()
                ops_delete += 1
            elif op.op_type == "ARM":
                if not stack:
                    raise ValueError(f"ARM on a rule that is not installed: {op.rule}")
                armed.append(op.rule)
                ops_arm += 1
            elif op.op_type == "DELETE_BATCH":
                for key in [k for k in tbl if k[3] == op.rule.match_vlan]:
                    sizes[sw] -= len(tbl.pop(key))
                ops_delete += 1
            else:
                raise ValueError(f"Unknown op_type: {op.op_type}")

            if mk in tbl:
                sizes[sw] += len(tbl[mk]) - before
                if not tbl[mk]:
                    del tbl[mk]
            peak_rules[sw] = max(peak_rules[sw], sizes[sw])

    for rule in armed:  # every armed rule eventually idles out
        tables[rule.switch].pop(rule.match_key(), None)

    switch_overheads: dict[str, float] = {}
    for sw in switches:
        denom = max(len(old_cfg.get(sw, frozenset())), len(new_cfg.get(sw, frozenset())))
        if denom == 0:
            continue
        switch_overheads[sw] = (peak_rules[sw] - denom) / denom

    max_overhead = max(switch_overheads.values()) if switch_overheads else 0.0
    final_matches_target = all(
        frozenset(r for stack in tables[sw].values() for r in stack)
        == new_cfg.get(sw, frozenset())
        and all(len(stack) == 1 for stack in tables[sw].values())
        for sw in switches
    )

    return SimulationResult(
        ops_add=ops_add,
        ops_modify=ops_modify,
        ops_delete=ops_delete,
        ops_install=ops_add + ops_modify + ops_arm,
        ops_total=ops_add + ops_modify + ops_delete + ops_arm,
        peak_rules=peak_rules,
        switch_overheads=switch_overheads,
        max_overhead=max_overhead,
        final_matches_target=final_matches_target,
        ops_arm=ops_arm,
    )
