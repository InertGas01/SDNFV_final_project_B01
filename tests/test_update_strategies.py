from __future__ import annotations

from dataclasses import replace

import pytest

from src.exp.probe import PacketRecord, analyse, expected_hops, order_hops, select_pairs
from src.model.config import Rule
from src.model.consistency import check_update, classify
from src.model.scenarios import generate_scenario_routes
from src.model.strategy import build_configs, build_plan, run_tag
from src.model.update import IDLE_ARM_AT, FlowOp, Phase, UpdatePlan, apply_cleanup_mode
from src.sim.metrics import simulate_update
from src.topo.fattree import build_dev_fattree

TOPO = build_dev_fattree()
SCENARIOS = ("hosts", "routes", "both")
SAFE = (
    ("2pc", "delete"), ("2pc", "batch"), ("2pc", "idle"), ("2pc", "counter"),
    ("subset", "delete"), ("subset", "idle"), ("subset", "counter"),
)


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


@pytest.mark.parametrize("cleanup", ("delete", "batch", "idle", "counter"))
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


@pytest.mark.parametrize("cleanup", IDLE_ARM_AT)
def test_arm_timing_only_moves_the_arming(cleanup) -> None:
    _, cfgs = make("routes", "2pc")
    plan = build_plan(cfgs, 0, "2pc", cleanup, idle_timeout=1)
    *_, retract, arm = plan.phases
    assert retract.name == "phase2_retract" and retract.drain == IDLE_ARM_AT[cleanup]
    assert arm.await_expiry and arm.drain == 0
    assert {op.op_type for op in arm.ops} == {"ARM"}
    base = simulate_update(cfgs[0], cfgs[1], build_plan(cfgs, 0, "2pc", "idle"))
    res = simulate_update(cfgs[0], cfgs[1], plan)
    assert (res.ops_total, res.peak_rules) == (base.ops_total, base.peak_rules)
    assert res.final_matches_target


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("strategy", ("2pc", "subset"))
def test_checker_flags_arming_at_the_ingress_flip(scenario, strategy) -> None:
    # A silent pair's old rule expires as soon as it is armed, under a packet in flight.
    _, cfgs = make(scenario, strategy)
    res = check_update(TOPO, cfgs[0], cfgs[1], build_plan(cfgs, 0, strategy, "idle_ingress"))
    assert {v.kind for v in res.violations} == {"truncated"}


@pytest.mark.parametrize(
    "cleanup,lifetime,consistent",
    [
        ("idle_half", 0.4, True),   # packets live < D/2: arming at D/2 is still safe
        ("idle_half", 0.6, False),  # D/2 < lifetime < D
        ("idle", 0.6, True),
        ("delete", 0.6, True),
        ("idle", 1.5, False),       # a drain shorter than the packet lifetime
        ("delete", 1.5, False),
    ],
)
def test_checker_drain_must_outlast_packets(cleanup, lifetime, consistent) -> None:
    _, cfgs = make("routes", "2pc")
    plan = build_plan(cfgs, 0, "2pc", cleanup)
    assert check_update(TOPO, cfgs[0], cfgs[1], plan, lifetime=lifetime).consistent is consistent


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("strategy", ("2pc", "subset"))
def test_counter_shadows_ingress_instead_of_modifying(scenario, strategy) -> None:
    _, cfgs = make(scenario, strategy)
    for step in range(2):
        base = build_plan(cfgs, step, strategy, "delete")
        plan = build_plan(cfgs, step, strategy, "counter")
        _, flip, retract, cleanup = plan.phases
        assert cleanup.release_by_counters and retract.drain == 1.0
        assert not any(o.op_type == "MODIFY" and o.rule.role == "ingress" for o in flip.ops)
        shadowed = [o.rule for o in flip.ops if o.op_type == "ADD_ABOVE"]
        old_ingress = [o.rule for o in cleanup.ops if o.rule.role == "ingress"]
        assert len(shadowed) == len(old_ingress)
        assert {r.match_key() for r in shadowed} == {r.match_key() for r in old_ingress}
        # One more DELETE per shadowed ingress rule; nothing else changes.
        b = simulate_update(cfgs[step], cfgs[step + 1], base)
        c = simulate_update(cfgs[step], cfgs[step + 1], plan)
        assert c.final_matches_target
        assert c.ops_total == b.ops_total + len(shadowed)
        assert (c.ops_add, c.ops_modify) == (b.ops_add + len(shadowed), b.ops_modify - len(shadowed))
        for sw, peak in c.peak_rules.items():
            assert peak >= b.peak_rules[sw]


def test_shadowed_rule_counts_until_deleted() -> None:
    old = Rule("e_0_0", "ingress", 1, "aa", "bb", None, 2, 1, False, 1)
    new = replace(old, set_vlan=2, cookie=2)
    plan = UpdatePlan(1, 2, (
        Phase("flip", (FlowOp("ADD_ABOVE", new),)),
        Phase("cleanup", (FlowOp("DELETE", old),)),
    ))
    res = simulate_update({"e_0_0": frozenset({old})}, {"e_0_0": frozenset({new})}, plan)
    assert res.peak_rules == {"e_0_0": 2}
    assert res.final_matches_target


@pytest.mark.parametrize("lifetime,consistent", [(0.6, True), (1.5, False)])
def test_counter_worst_case_is_the_drain(lifetime, consistent) -> None:
    # Lost packets never balance the counters: the drain D is still the upper bound.
    _, cfgs = make("routes", "2pc")
    plan = build_plan(cfgs, 0, "2pc", "counter")
    assert check_update(TOPO, cfgs[0], cfgs[1], plan, lifetime=lifetime).consistent is consistent


def test_invalid_combinations_are_rejected() -> None:
    _, cfgs = make("routes", "subset")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "subset", "batch")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "naive", "idle")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "2pc", "idle", idle_timeout=0)
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "naive", "idle_ingress")
    with pytest.raises(ValueError):
        build_plan(cfgs, 0, "naive", "counter")
    with pytest.raises(ValueError):  # ingress flipped in place: no frozen old counter
        apply_cleanup_mode(build_plan(cfgs, 0, "subset", "delete"), "counter")


def test_baseline_result_name_is_unchanged() -> None:
    assert run_tag("dev", "hosts", 1, "2pc", "delete") == "dev_hosts_seed1"
    assert run_tag("dev", "hosts", 1, "2pc", "idle") == "dev_hosts_seed1_2pc_idle"
    assert run_tag("dev", "hosts", 1, "2pc", "idle_half") == "dev_hosts_seed1_2pc_idle_half"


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


def _analyse(observed, sent_at, rates=None):
    routes, cfgs = make("routes", "2pc")
    pair = next(p for p in sorted(routes[0]) if routes[0][p] != routes[1][p])
    expected = [{pair: expected_hops(TOPO, c, pair, r[pair])} for c, r in zip(cfgs, routes)]
    hops = observed(expected, pair)
    steps = [{"t_start": 10.0, "t_end": 12.0}, {"t_start": 20.0, "t_end": 22.0}]
    packets = {(0, 0): PacketRecord(sent_at, True, hops)}
    rates = {pair: rates} if rates else None
    return analyse(TOPO, [pair], {pair: "rerouted"}, expected, {0: 1}, packets, steps, rates=rates)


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


def test_analysis_splits_verdicts_by_traffic_class() -> None:
    res = _analyse(lambda e, p: list(e[0][p])[:2], 11.0, rates="sparse")
    assert res["verdicts_by_rate"] == {"sparse": {"truncated": 1}}
    assert res["violation_examples"][0]["rate"] == "sparse"
    assert _analyse(lambda e, p: list(e[0][p]), 11.0)["verdicts_by_rate"] == {"busy": {"consistent": 1}}


def test_order_hops_keeps_stray_emissions() -> None:
    stray = ("c_0_0", 1, 1)
    assert order_hops(TOPO, "h_0_0_0", [stray]) == (stray,)


def test_probe_pairs_cover_every_kind() -> None:
    routes, _ = make("both", "2pc")
    kinds = set(select_pairs(routes, 12, 0).values())
    assert {"rerouted", "removed", "stable"} <= kinds
