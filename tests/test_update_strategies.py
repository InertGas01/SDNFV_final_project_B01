from __future__ import annotations

from dataclasses import replace

import pytest

from src.exp.probe import PacketRecord, analyse, expected_hops, order_hops, select_pairs
from src.model.config import Rule
from src.model.consistency import check_update, classify
from src.model.scenarios import generate_scenario_routes
from src.model.strategy import build_configs, build_plan, run_tag
from src.model.update import FlowOp, Phase, UpdatePlan
from src.sim.metrics import simulate_update
from src.topo.fattree import build_dev_fattree

TOPO = build_dev_fattree()
SCENARIOS = ("hosts", "routes", "both")
SAFE = (("2pc", "delete"), ("2pc", "batch"), ("2pc", "idle"), ("subset", "delete"), ("subset", "idle"))


def make(scenario: str, strategy: str, seed: int = 0):
    routes = generate_scenario_routes(TOPO, scenario=scenario, seed=seed, steps=2)
    return routes, build_configs(TOPO, routes, strategy)


def without_drain(plan: UpdatePlan) -> UpdatePlan:
    return replace(plan, phases=tuple(replace(p, drain=False) for p in plan.phases))


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("strategy,cleanup", SAFE)
def test_safe_updates_reach_target_and_are_consistent(scenario, strategy, cleanup) -> None:
    for seed in range(3):
        _, cfgs = make(scenario, strategy, seed)
        for step in range(2):
            plan = build_plan(cfgs, step, strategy, cleanup)
            assert simulate_update(cfgs[step], cfgs[step + 1], plan).final_matches_target
            res = check_update(TOPO, cfgs[step], cfgs[step + 1], plan)
            assert res.pairs_checked > 0
            assert res.consistent, res.violations[:3]


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_checker_flags_naive_update(scenario) -> None:
    _, cfgs = make(scenario, "naive")
    plan = build_plan(cfgs, 0, "naive")
    assert simulate_update(cfgs[0], cfgs[1], plan).final_matches_target
    assert not check_update(TOPO, cfgs[0], cfgs[1], plan).consistent


@pytest.mark.parametrize("cleanup", ("delete", "batch", "idle"))
def test_checker_flags_missing_drain(cleanup) -> None:
    _, cfgs = make("routes", "2pc")
    plan = without_drain(build_plan(cfgs, 0, "2pc", cleanup))
    assert not check_update(TOPO, cfgs[0], cfgs[1], plan).consistent


def test_checker_flags_ingress_before_internal() -> None:
    _, cfgs = make("routes", "2pc")
    plan = build_plan(cfgs, 0, "2pc")
    p1, p2, *rest = plan.phases
    bad = replace(plan, phases=(p2, p1, *rest))
    assert not check_update(TOPO, cfgs[0], cfgs[1], bad).consistent


def test_checker_flags_removed_pair_torn_down_in_one_phase() -> None:
    # The original 2PC deleted ingress and internal rules of removed pairs together.
    _, cfgs = make("hosts", "2pc")
    p1, p2, retract, cleanup = build_plan(cfgs, 0, "2pc").phases
    assert retract.ops
    bad = UpdatePlan(1, 2, (p1, replace(p2, drain=True), replace(cleanup, ops=cleanup.ops + retract.ops)))
    res = check_update(TOPO, cfgs[0], cfgs[1], bad)
    assert {v.kind for v in res.violations} == {"truncated"}


def test_subset_leaves_unchanged_pairs_alone() -> None:
    routes, cfgs = make("both", "subset")
    for step in range(2):
        old, new = routes[step], routes[step + 1]
        unchanged = {
            (TOPO.host_mac[s], TOPO.host_mac[d]) for (s, d), path in old.items() if new.get((s, d)) == path
        }
        assert unchanged
        for phase in build_plan(cfgs, step, "subset").phases:
            for op in phase.ops:
                assert (op.rule.eth_src, op.rule.eth_dst) not in unchanged


def test_subset_pure_extension_only_installs() -> None:
    routes, _ = make("hosts", "2pc")
    grow = [routes[1], routes[0]]  # reverse of a host removal
    cfgs = build_configs(TOPO, grow, "subset")
    res = simulate_update(cfgs[0], cfgs[1], build_plan(cfgs, 0, "subset"))
    assert res.final_matches_target
    assert res.ops_delete == res.ops_modify == 0
    assert res.max_overhead == 0.0
    assert res.ops_add == sum(len(routes[0][p]) for p in set(routes[0]) - set(routes[1]))


def test_cleanup_message_counts() -> None:
    _, cfgs = make("routes", "2pc")
    res = {
        c: simulate_update(cfgs[0], cfgs[1], build_plan(cfgs, 0, "2pc", c))
        for c in ("delete", "batch", "idle")
    }
    assert res["idle"].ops_arm == res["delete"].ops_delete
    assert res["idle"].ops_total == res["delete"].ops_total
    assert res["batch"].ops_delete == len(TOPO.switches)
    assert len({r.max_overhead for r in res.values()}) == 1
    assert all(r.final_matches_target for r in res.values())


def test_invalid_combinations_are_rejected() -> None:
    _, cfgs = make("routes", "subset")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "subset", "batch")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "naive", "idle")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "2pc", "idle", idle_timeout=0)


def test_baseline_result_name_is_unchanged() -> None:
    assert run_tag("dev", "hosts", 1, "2pc", "delete") == "dev_hosts_seed1"
    assert run_tag("dev", "hosts", 1, "2pc", "idle") == "dev_hosts_seed1_2pc_idle"


def test_arm_requires_installed_rule() -> None:
    rule = Rule("e_0_0", "internal", None, "aa", "bb", 1, 2, None, False, 1)
    plan = UpdatePlan(1, 2, (Phase("x", (FlowOp("ARM", rule, 2),)),))
    with pytest.raises(ValueError):
        simulate_update({"e_0_0": frozenset()}, {"e_0_0": frozenset()}, plan)


# ---- packet capture analysis


def test_classify() -> None:
    old, new = ("a", "b", "c"), ("a", "x", "c")
    allowed = {(old, True), (new, True)}
    assert classify(old, True, allowed) == "consistent"
    assert classify(("a", "b", "x"), True, allowed) == "mixed"
    assert classify(("a", "b"), False, allowed) == "truncated"
    assert classify((), False, allowed) == "unexpected_drop"
    assert classify((), False, allowed | {((), False)}) == "consistent"


def _analyse(observed, sent_at):
    routes, cfgs = make("routes", "2pc")
    pair = next(p for p in sorted(routes[0]) if routes[0][p] != routes[1][p])
    expected = [{pair: expected_hops(TOPO, c, pair, r[pair])} for c, r in zip(cfgs, routes)]
    hops = observed(expected, pair)
    steps = [{"t_start": 10.0, "t_end": 12.0}, {"t_start": 20.0, "t_end": 22.0}]
    packets = {(0, 0): PacketRecord(sent_at, True, hops)}
    return analyse(TOPO, [pair], {pair: "rerouted"}, expected, {0: 1}, packets, steps)


def test_analysis_accepts_either_config_during_update_in_any_capture_order() -> None:
    for i in (0, 1):
        res = _analyse(lambda e, p: list(reversed(e[i][p])), 11.0)
        assert res["consistent"], res
        assert res["consistent_by_config"] == {f"C{i}": 1}


def test_analysis_rejects_outdated_mixed_duplicated_and_lost_packets() -> None:
    assert not _analyse(lambda e, p: list(e[0][p]), 15.0)["consistent"]  # old config after update
    assert not _analyse(lambda e, p: list(e[0][p]) + [e[0][p][0]], 11.0)["consistent"]
    assert not _analyse(lambda e, p: [e[0][p][0]] + list(e[1][p])[1:], 11.0)["consistent"]
    assert _analyse(lambda e, p: list(e[0][p])[:2], 11.0)["verdicts"] == {"truncated": 1}
    assert _analyse(lambda e, p: [], 11.0)["verdicts"] == {"unexpected_drop": 1}


def test_order_hops_keeps_stray_emissions() -> None:
    stray = ("c_0_0", 1, 1)
    assert order_hops(TOPO, "h_0_0_0", [stray]) == (stray,)


def test_probe_pairs_cover_every_kind() -> None:
    routes, _ = make("both", "2pc")
    kinds = set(select_pairs(routes, 12, 0).values())
    assert {"rerouted", "removed", "stable"} <= kinds
