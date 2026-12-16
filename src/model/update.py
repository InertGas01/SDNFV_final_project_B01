from __future__ import annotations

from dataclasses import dataclass, replace
import random

from src.model.config import Config, Rule


@dataclass(frozen=True)
class FlowOp:
    """One FlowMod message.

    op_type:
      ADD / MODIFY / DELETE  one rule
      ADD_ABOVE      install the rule above an installed one with the same match, which stays
                     (shadowed, its packet counter frozen) until it is deleted
      ARM            re-ADD an already installed rule with an idle (soft) timeout
      DELETE_BATCH   one non-strict DELETE removing every rule on rule.switch whose
                     match_vlan equals rule.match_vlan (rule is only a representative)
    """

    op_type: str
    rule: Rule
    idle_timeout: int = 0


@dataclass(frozen=True)
class Phase:
    """drain: wait this fraction of the drain time D after the phase (0 = no wait).

    release_by_counters: the drain before this phase ends early, pair by pair: a pair's ops
    are sent once rule counters show that its old packets have all left the network (see
    apply_cleanup_mode). The drain stays the upper bound.
    """

    name: str
    ops: tuple[FlowOp, ...]
    barrier: bool = True
    drain: float = 0.0
    await_expiry: bool = False
    release_by_counters: bool = False


@dataclass(frozen=True)
class UpdatePlan:
    old_version: int
    new_version: int
    phases: tuple[Phase, ...]


def build_2pc_plan(
    old_cfg: Config,
    new_cfg: Config,
    old_version: int,
    new_version: int,
    shadow_ingress: bool = False,
) -> UpdatePlan:
    return _build_versioned_plan(
        old_cfg, new_cfg, old_version, new_version, False, shadow_ingress
    )


def build_subset_plan(
    old_cfg: Config,
    new_cfg: Config,
    old_version: int,
    new_version: int,
    shadow_ingress: bool = False,
) -> UpdatePlan:
    """Touch only added / removed / changed paths.

    Expects configs whose unchanged pairs keep their previous version tag (see
    strategy.build_configs), so that unchanged rules are equal in both configs.
    """
    return _build_versioned_plan(old_cfg, new_cfg, old_version, new_version, True, shadow_ingress)


def _build_versioned_plan(
    old_cfg: Config,
    new_cfg: Config,
    old_version: int,
    new_version: int,
    skip_unchanged: bool,
    shadow_ingress: bool = False,
) -> UpdatePlan:
    """shadow_ingress: flip an ingress rule by installing the new one above it (ADD_ABOVE)
    and delete the old one with the cleanup, instead of a MODIFY in place. The old rule's
    packet counter then holds exactly the packets stamped with the old version.
    """
    phase1_ops: list[FlowOp] = []
    phase2_ops: list[FlowOp] = []
    phase2_deletes: list[FlowOp] = []
    phase3_ops: list[FlowOp] = []

    for sw in sorted(set(old_cfg) | set(new_cfg)):
        old_rules = old_cfg.get(sw, frozenset())
        new_rules = new_cfg.get(sw, frozenset())
        if skip_unchanged:
            old_rules, new_rules = old_rules - new_rules, new_rules - old_rules

        old_ingress = {r.match_key(): r for r in old_rules if r.role in ("ingress", "local")}
        new_ingress = {r.match_key(): r for r in new_rules if r.role in ("ingress", "local")}

        for r in new_rules:
            if r.role in ("internal", "egress"):
                phase1_ops.append(FlowOp("ADD", r))

        for mk, r in new_ingress.items():
            if mk not in old_ingress:
                phase2_ops.append(FlowOp("ADD", r))
            elif shadow_ingress and r.role == "ingress":
                phase2_ops.append(FlowOp("ADD_ABOVE", r))
                phase3_ops.append(FlowOp("DELETE", old_ingress[mk]))
            else:
                phase2_ops.append(FlowOp("MODIFY", r))

        # A vanished pair must stop entering the network before the drain. Deleting its
        # ingress rule together with its internal rules would drop in-flight packets
        # mid-path, which is neither the old nor the new behaviour.
        for mk, r in old_ingress.items():
            if mk not in new_ingress:
                phase2_deletes.append(FlowOp("DELETE", r))

        for r in old_rules:
            if r.role in ("internal", "egress"):
                phase3_ops.append(FlowOp("DELETE", r))

    return UpdatePlan(
        old_version=old_version,
        new_version=new_version,
        phases=(
            Phase("phase1_internal", tuple(phase1_ops)),
            Phase("phase2_ingress", tuple(phase2_ops)),
            # Own phase, so the rule-count peak between the two stays observable.
            Phase("phase2_retract", tuple(phase2_deletes), drain=1.0),
            Phase("phase3_cleanup", tuple(phase3_ops)),
        ),
    )


def build_naive_plan(old_cfg: Config, new_cfg: Config, seed: int = 0) -> UpdatePlan:
    """Unversioned in-place overwrite, switch by switch in random order.

    Negative control for the consistency checks: it is NOT per-packet consistent.
    """
    switches = sorted(set(old_cfg) | set(new_cfg))
    random.Random(seed).shuffle(switches)
    ops: list[FlowOp] = []
    for sw in switches:
        old = {r.match_key(): r for r in old_cfg.get(sw, frozenset())}
        new = {r.match_key(): r for r in new_cfg.get(sw, frozenset())}
        for mk, r in new.items():
            if mk not in old:
                ops.append(FlowOp("ADD", r))
            elif old[mk] != r:
                ops.append(FlowOp("MODIFY", r))
        ops.extend(FlowOp("DELETE", r) for mk, r in old.items() if mk not in new)
    return UpdatePlan(1, 1, (Phase("naive_overwrite", tuple(ops)),))


# Soft-timeout cleanup modes -> when the old rules are armed, as a fraction of the drain D
# after the ingress flip.
IDLE_ARM_AT = {"idle": 1.0, "idle_half": 0.5, "idle_ingress": 0.0}


def apply_cleanup_mode(plan: UpdatePlan, mode: str, idle_timeout: int = 2) -> UpdatePlan:
    """Choose how phase3_cleanup removes old internal / egress rules.

    delete        one DELETE per rule after the drain (baseline)
    batch         one DELETE per (switch, old VLAN) after the drain; 2PC only
    idle          after the drain D, re-ADD each old rule with an idle (soft) timeout and
                  let the switch expire it
    idle_half     the same, but arm D/2 after the ingress flip
    idle_ingress  the same, but arm right after the ingress flip (no drain)
    counter       delete each pair's old rules as soon as its old-version packets have all
                  left: the frozen counter of its old (shadowed) ingress rule equals that of
                  its old egress rule. Needs a plan built with shadow_ingress. Pairs that
                  cannot be counted (their ingress rule was retracted) and lost packets fall
                  back to the drain D, so the worst case is the delete mode's.

    Arming always comes after the ingress flip: an armed rule of a silent host pair would
    otherwise expire while the ingress still stamps the old version. OVS keeps a rule's
    last-used time when it is replaced, so a rule that has been silent for longer than the
    timeout expires as soon as it is armed, not idle_timeout later. Arming before the drain
    has ended is therefore not per-packet consistent in general: idle_half is as safe as a
    drain of D/2, idle_ingress as safe as no drain. Busy flows are protected anyway, as long
    as their packets arrive less than idle_timeout apart.
    """
    if mode == "delete":
        return plan
    cleanup = plan.phases[-1]
    if cleanup.name != "phase3_cleanup":
        raise ValueError(f"cleanup mode {mode!r} needs a versioned plan (2pc or subset)")
    head = plan.phases[:-1]
    if mode == "batch":
        seen: dict[tuple[str, int | None], Rule] = {}
        for op in cleanup.ops:
            seen.setdefault((op.rule.switch, op.rule.match_vlan), op.rule)
        new_cleanup = replace(cleanup, ops=tuple(FlowOp("DELETE_BATCH", r) for r in seen.values()))
        return replace(plan, phases=(*head, new_cleanup))
    if mode == "counter":
        if any(op.op_type == "MODIFY" and op.rule.role == "ingress" for p in head for op in p.ops):
            raise ValueError("counter cleanup needs a plan built with shadow_ingress=True")
        return replace(plan, phases=(*head, replace(cleanup, release_by_counters=True)))
    if mode not in IDLE_ARM_AT:
        raise ValueError(f"Unknown cleanup mode: {mode}")
    if not 1 <= idle_timeout <= 65535:
        raise ValueError("idle_timeout must be in 1..65535 seconds")
    *before, retract = head
    if retract.name != "phase2_retract":
        raise ValueError("expected phase2_retract before phase3_cleanup")
    arm = Phase(
        "phase3_arm_timeout",
        tuple(FlowOp("ARM", op.rule, idle_timeout) for op in cleanup.ops),
        await_expiry=True,
    )
    return replace(plan, phases=(*before, replace(retract, drain=IDLE_ARM_AT[mode]), arm))
