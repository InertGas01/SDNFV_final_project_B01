from __future__ import annotations

from src.model.config import Config, build_config
from src.model.update import (
    IDLE_ARM_AT,
    UpdatePlan,
    apply_cleanup_mode,
    build_2pc_plan,
    build_naive_plan,
    build_subset_plan,
)
from src.topo.fattree import FatTreeTopology

Routes = dict[tuple[str, str], list[str]]

STRATEGIES = ("2pc", "subset", "naive")
CLEANUP_MODES = ("delete", "batch", *IDLE_ARM_AT, "counter")


def validate(strategy: str, cleanup: str) -> None:
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown strategy: {strategy}")
    if cleanup not in CLEANUP_MODES:
        raise ValueError(f"Unknown cleanup mode: {cleanup}")
    if strategy == "naive" and cleanup != "delete":
        raise ValueError("naive has no cleanup phase; use cleanup=delete")
    if strategy == "subset" and cleanup == "batch":
        # Unchanged pairs share the old VLAN, so a VLAN-wide delete would remove live rules.
        raise ValueError("batch cleanup is unsafe with subset")


def build_configs(topo: FatTreeTopology, route_seq: list[Routes], strategy: str) -> list[Config]:
    """Configs C0..Cn, tagged the way the given strategy needs."""
    if strategy == "2pc":
        return [build_config(topo, r, version=i + 1) for i, r in enumerate(route_seq)]
    if strategy == "naive":
        return [build_config(topo, r, version=1) for r in route_seq]
    if strategy != "subset":
        raise ValueError(f"Unknown strategy: {strategy}")

    configs: list[Config] = []
    prev_routes: Routes = {}
    prev_versions: dict[tuple[str, str], int] = {}
    for i, routes in enumerate(route_seq):
        versions = {
            pair: prev_versions[pair] if prev_routes.get(pair) == path else i + 1
            for pair, path in routes.items()
        }
        configs.append(build_config(topo, routes, version=i + 1, pair_versions=versions))
        prev_routes, prev_versions = routes, versions
    return configs


def build_plan(
    configs: list[Config],
    step: int,
    strategy: str,
    cleanup: str = "delete",
    idle_timeout: int = 2,
    seed: int = 0,
) -> UpdatePlan:
    """Update plan for C[step] -> C[step + 1]."""
    validate(strategy, cleanup)
    old_cfg, new_cfg = configs[step], configs[step + 1]
    if strategy == "naive":
        return build_naive_plan(old_cfg, new_cfg, seed=seed)
    builder = build_2pc_plan if strategy == "2pc" else build_subset_plan
    plan = builder(old_cfg, new_cfg, step + 1, step + 2, shadow_ingress=cleanup == "counter")
    return apply_cleanup_mode(plan, cleanup, idle_timeout)


def run_tag(scale: str, scenario: str, seed: int, strategy: str, cleanup: str) -> str:
    """2pc + delete keeps the original file name of the baseline results."""
    tag = f"{scale}_{scenario}_seed{seed}"
    return tag if (strategy, cleanup) == ("2pc", "delete") else f"{tag}_{strategy}_{cleanup}"
