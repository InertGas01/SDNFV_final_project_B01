from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import time

from os_ken.base import app_manager
from os_ken.controller import ofp_event
from os_ken.controller.handler import (
    CONFIG_DISPATCHER,
    DEAD_DISPATCHER,
    MAIN_DISPATCHER,
    set_ev_cls,
)
from os_ken.lib import hub
from os_ken.ofproto import ofproto_v1_3

from src.model.config import Config, Rule
from src.model.scenarios import generate_scenario_routes
from src.model.strategy import build_configs, build_plan, run_tag, validate
from src.model.update import FlowOp, Phase, UpdatePlan
from src.sim.metrics import simulate_update
from src.topo.fattree import build_dev_fattree, build_paper_fattree


class FlowCountQuery:
    """One flow-count query to every switch, matched to its replies by xid."""

    def __init__(self, xids: dict[tuple[int, int], int], started: float):
        self.pending = xids  # (dpid, xid) -> dpid
        self.started = started
        self.counts: dict[int, int] = {}
        self.done = hub.Event()


class FlowStatsQuery:
    """One per-rule packet-count query to some switches (multipart replies)."""

    def __init__(self, xids: dict[tuple[int, int], int]):
        self.pending = xids  # (dpid, xid) -> dpid
        self.stats: list[tuple[int, object]] = []  # (dpid, OFPFlowStats)
        self.done = hub.Event()


class ConsistentUpdateApp(app_manager.OSKenApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]
    FLOW_PRIORITY = 100

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scale = os.environ.get("SDN_SCALE", "dev")
        self.scenario = os.environ.get("SDN_SCENARIO", "routes")
        self.seed = int(os.environ.get("SDN_SEED", "0"))
        self.drain_sec = float(os.environ.get("SDN_DRAIN_SEC", "2.0"))
        self.init_wait_sec = float(os.environ.get("SDN_INIT_WAIT_SEC", "2.0"))

        self.strategy = os.environ.get("SDN_STRATEGY", "2pc")
        self.cleanup = os.environ.get("SDN_CLEANUP", "delete")
        validate(self.strategy, self.cleanup)
        self.idle_timeout = int(os.environ.get("SDN_IDLE_TIMEOUT", "2"))
        self.poll_interval = float(os.environ.get("SDN_POLL_INTERVAL", "0.1"))
        # Counter cleanup: act on no counter read earlier than this after the ingress flip.
        self.counter_settle = float(os.environ.get("SDN_COUNTER_SETTLE_SEC", "0"))
        self.counter_poll = float(os.environ.get("SDN_COUNTER_POLL_SEC", "0.1"))
        # Release a pair this long after its old egress count reached its old ingress count
        # (one OVS revalidator period, other_config:max-revalidator; see _release_by_counters).
        self.counter_guard = float(os.environ.get("SDN_COUNTER_GUARD_SEC", "0.5"))
        # Pause between switches; only meaningful to widen the naive update's race window.
        self.switch_gap = float(os.environ.get("SDN_SWITCH_GAP_SEC", "0"))
        self.results_dir = Path(os.environ.get("SDN_RESULTS_DIR", "results"))
        # Shared with run_mininet.py; when set, wait for its probes before updating.
        run_dir = os.environ.get("SDN_RUN_DIR")
        self.run_dir = Path(run_dir) if run_dir else None

        self.topo = build_paper_fattree() if self.scale == "paper" else build_dev_fattree()
        self.dpid_to_sw = {dpid: sw for sw, dpid in self.topo.switch_dpid.items()}
        self.sw_to_dpid = dict(self.topo.switch_dpid)

        self.datapaths: dict[int, object] = {}
        self.started = False

        self.barrier_pending: set[int] = set()
        self.barrier_event = hub.Event()

        self.queries: list[FlowCountQuery] = []
        self.stats_queries: list[FlowStatsQuery] = []
        # Priority of each installed rule; ADD_ABOVE stacks rules with the same match.
        self.rule_priority: dict[Rule, int] = {}
        self.top_priority: dict[tuple, int] = {}
        self.of_errors = 0
        self.polling = False
        self.samples: list[dict] = []
        self.poll_timeouts = 0
        self.step_label = 0
        self.phase_label = ""

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        datapath = ev.msg.datapath
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        clear_mod = parser.OFPFlowMod(
            datapath=datapath,
            table_id=ofproto.OFPTT_ALL,
            command=ofproto.OFPFC_DELETE,
            out_port=ofproto.OFPP_ANY,
            out_group=ofproto.OFPG_ANY,
            match=parser.OFPMatch(),
        )
        datapath.send_msg(clear_mod)

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def state_change_handler(self, ev):
        datapath = ev.datapath
        if datapath.id is None:
            return
        if ev.state == MAIN_DISPATCHER:
            self.datapaths[datapath.id] = datapath
            self.logger.info(
                "Switch connected: dpid=%s (%d/%d)",
                datapath.id,
                len(self.datapaths),
                len(self.topo.switches),
            )
            if not self.started and len(self.datapaths) == len(self.topo.switches):
                self.started = True
                hub.spawn(self._run_experiment)
        elif ev.state == DEAD_DISPATCHER:
            self.datapaths.pop(datapath.id, None)

    @set_ev_cls(ofp_event.EventOFPBarrierReply, MAIN_DISPATCHER)
    def barrier_reply_handler(self, ev):
        dpid = ev.msg.datapath.id
        if dpid in self.barrier_pending:
            self.barrier_pending.remove(dpid)
            if not self.barrier_pending:
                self.barrier_event.set()

    @set_ev_cls(ofp_event.EventOFPAggregateStatsReply, MAIN_DISPATCHER)
    def aggregate_stats_reply_handler(self, ev):
        key = (ev.msg.datapath.id, ev.msg.xid)
        body = ev.msg.body
        flow_count = body[0].flow_count if isinstance(body, list) else body.flow_count
        for query in self.queries:
            if key in query.pending:
                del query.pending[key]
                query.counts[key[0]] = int(flow_count)
                if not query.pending:
                    query.done.set()
                return

    @set_ev_cls(ofp_event.EventOFPFlowStatsReply, MAIN_DISPATCHER)
    def flow_stats_reply_handler(self, ev):
        msg = ev.msg
        key = (msg.datapath.id, msg.xid)
        for query in self.stats_queries:
            if key in query.pending:
                query.stats.extend((key[0], st) for st in msg.body)
                if not msg.flags & msg.datapath.ofproto.OFPMPF_REPLY_MORE:
                    del query.pending[key]
                    if not query.pending:
                        query.done.set()
                return

    @set_ev_cls(ofp_event.EventOFPErrorMsg, [CONFIG_DISPATCHER, MAIN_DISPATCHER])
    def error_handler(self, ev):
        self.of_errors += 1
        self.logger.error("OpenFlow error: type=%s code=%s", ev.msg.type, ev.msg.code)

    def _build_match(self, datapath, rule: Rule):
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        kwargs = {
            "eth_src": rule.eth_src,
            "eth_dst": rule.eth_dst,
        }
        if rule.in_port is not None:
            kwargs["in_port"] = rule.in_port
        if rule.match_vlan is not None:
            kwargs["vlan_vid"] = ofproto.OFPVID_PRESENT | rule.match_vlan
        else:
            kwargs["vlan_vid"] = ofproto.OFPVID_NONE
        return parser.OFPMatch(**kwargs)

    def _build_instructions(self, datapath, rule: Rule):
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        actions = []
        if rule.set_vlan is not None:
            actions.append(parser.OFPActionPushVlan(0x8100))
            actions.append(
                parser.OFPActionSetField(vlan_vid=ofproto.OFPVID_PRESENT | rule.set_vlan)
            )
        if rule.pop_vlan:
            actions.append(parser.OFPActionPopVlan())
        actions.append(parser.OFPActionOutput(rule.out_port))
        return [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]

    def _send_rule_op(self, op_type: str, rule: Rule, idle_timeout: int = 0) -> None:
        dpid = self.sw_to_dpid[rule.switch]
        datapath = self.datapaths[dpid]
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        match = self._build_match(datapath, rule)
        key = (rule.switch, rule.match_key())
        top = self.top_priority.get(key, self.FLOW_PRIORITY)
        if op_type == "ADD_ABOVE":
            priority = top + 1
        elif op_type == "DELETE":
            priority = self.rule_priority.pop(rule, top)
        else:
            priority = top
        if op_type in ("ADD", "ARM", "MODIFY", "ADD_ABOVE"):
            self.rule_priority[rule] = priority
            self.top_priority[key] = priority

        if op_type in ("ADD", "ARM", "ADD_ABOVE"):
            # ADD with an identical match and priority replaces the rule. MODIFY could not
            # be used to arm it: OpenFlow MODIFY leaves existing timeouts unchanged.
            mod = parser.OFPFlowMod(
                datapath=datapath,
                table_id=0,
                command=ofproto.OFPFC_ADD,
                cookie=rule.cookie,
                idle_timeout=idle_timeout,
                priority=priority,
                match=match,
                instructions=self._build_instructions(datapath, rule),
            )
        elif op_type == "MODIFY":
            mod = parser.OFPFlowMod(
                datapath=datapath,
                table_id=0,
                command=ofproto.OFPFC_MODIFY_STRICT,
                cookie=rule.cookie,
                cookie_mask=0,
                priority=priority,
                match=match,
                instructions=self._build_instructions(datapath, rule),
            )
        elif op_type == "DELETE":
            mod = parser.OFPFlowMod(
                datapath=datapath,
                table_id=0,
                command=ofproto.OFPFC_DELETE_STRICT,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                priority=priority,
                match=match,
            )
        elif op_type == "DELETE_BATCH":
            # Matches on VLAN rather than cookie: MODIFY does not rewrite cookies, so live
            # ingress rules still carry the old one.
            mod = parser.OFPFlowMod(
                datapath=datapath,
                table_id=0,
                command=ofproto.OFPFC_DELETE,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                match=parser.OFPMatch(vlan_vid=ofproto.OFPVID_PRESENT | rule.match_vlan),
            )
        else:
            raise ValueError(f"Unsupported op_type: {op_type}")

        datapath.send_msg(mod)

    def _barrier_all(self, timeout: float = 60.0) -> None:
        dpids = list(self.datapaths.keys())
        self.barrier_pending = set(dpids)
        self.barrier_event = hub.Event()
        for dpid in dpids:
            dp = self.datapaths[dpid]
            dp.send_msg(dp.ofproto_parser.OFPBarrierRequest(dp))
        if not self.barrier_event.wait(timeout=timeout):
            raise TimeoutError(f"Barrier timeout waiting for dpids: {sorted(self.barrier_pending)}")

    def _send_flow_count_query(self) -> FlowCountQuery:
        query = FlowCountQuery({}, time.time())
        self.queries.append(query)
        requests = []
        for dpid, dp in list(self.datapaths.items()):
            ofproto = dp.ofproto
            parser = dp.ofproto_parser
            req = parser.OFPAggregateStatsRequest(
                dp,
                flags=0,
                table_id=ofproto.OFPTT_ALL,
                out_port=ofproto.OFPP_ANY,
                out_group=ofproto.OFPG_ANY,
                cookie=0,
                cookie_mask=0,
                match=parser.OFPMatch(),
            )
            dp.set_xid(req)
            query.pending[(dpid, req.xid)] = dpid
            requests.append((dp, req))
        # Register every xid first: send_msg may yield and let replies in.
        for dp, req in requests:
            dp.send_msg(req)
        return query

    def _wait_flow_count_query(self, query: FlowCountQuery, timeout: float) -> dict[str, int]:
        try:
            if not query.done.wait(timeout=timeout):
                missing = sorted(set(query.pending.values()))
                raise TimeoutError(f"Stats timeout waiting for dpids: {missing}")
        finally:
            self.queries.remove(query)
        return {self.dpid_to_sw[dpid]: count for dpid, count in query.counts.items()}

    def _query_flow_counts(self, timeout: float = 60.0) -> dict[str, int]:
        return self._wait_flow_count_query(self._send_flow_count_query(), timeout)

    def _poll_loop(self) -> None:
        """Sample every switch's flow count every poll_interval seconds during an update."""
        while self.polling:
            begin = time.time()
            query = self._send_flow_count_query()
            step, phase = self.step_label, self.phase_label
            try:
                counts = self._wait_flow_count_query(query, timeout=5.0)
            except TimeoutError:
                self.poll_timeouts += 1
            else:
                if self.polling:
                    self._record_sample(begin, step, phase, counts)
            hub.sleep(max(0.0, self.poll_interval - (time.time() - begin)))

    def _record_sample(self, t: float, step: int, phase: str, counts: dict[str, int]) -> None:
        self.samples.append(
            {"t": t, "t_reply": time.time(), "step": step, "phase": phase, "counts": counts}
        )

    def _wait_for_expiry(self, expected: dict[str, int]) -> bool:
        """Wait until armed rules have idled out (OVS only checks about once a second)."""
        deadline = time.time() + self.idle_timeout + 20.0
        while time.time() < deadline:
            if self._query_flow_counts() == expected:
                return True
            hub.sleep(max(self.poll_interval, 0.05))
        return False

    def _query_packet_counts(self, switches: set[str], timeout: float = 5.0) -> dict[tuple, int]:
        """-> {(switch, match_key, priority): packet_count} of every rule on the switches."""
        query = FlowStatsQuery({})
        self.stats_queries.append(query)
        requests = []
        for sw in switches:
            dp = self.datapaths[self.sw_to_dpid[sw]]
            ofproto, parser = dp.ofproto, dp.ofproto_parser
            req = parser.OFPFlowStatsRequest(
                dp, 0, 0, ofproto.OFPP_ANY, ofproto.OFPG_ANY, 0, 0, parser.OFPMatch()
            )
            dp.set_xid(req)
            query.pending[(dp.id, req.xid)] = dp.id
            requests.append((dp, req))
        try:
            for dp, req in requests:
                dp.send_msg(req)
            if not query.done.wait(timeout=timeout):
                raise TimeoutError("Flow stats timeout")
        finally:
            self.stats_queries.remove(query)
        counts = {}
        for dpid, st in query.stats:
            m = st.match
            vid = m.get("vlan_vid", 0)
            vlan = vid & 0x0FFF if vid & 0x1000 else None
            mk = (m.get("in_port"), m.get("eth_src"), m.get("eth_dst"), vlan)
            counts[(self.dpid_to_sw[dpid], mk, st.priority)] = st.packet_count
        return counts

    def _release_by_counters(self, phase: Phase, t_flip: float, fallback_at: float) -> dict:
        """Send each pair's cleanup ops once its old version is quiescent.

        Every old-version packet of a pair passed its old ingress rule (stamped) and, unless
        lost, its old egress rule (untagged and delivered). The old ingress rule is shadowed
        since the flip, so its count is final once OVS has credited the last datapath stats;
        egress counts can only lag behind. Hence egress >= ingress, read after the settle
        time, means no old packet of the pair is left in the network.

        Except for one OVS effect: when the flip makes a revalidator re-translate a cached
        datapath flow, the packets that flow handled since its last stats push are credited
        to the rules of the new translation. So the last few old packets of a busy pair count
        for its new ingress rule, never for the old one. They entered at most one revalidator
        period after the last counted one and follow it on the same path, so they are out one
        such period after the egress count reached the ingress count: the guard.
        """
        groups: dict[tuple[str, str], list[FlowOp]] = {}
        for op in phase.ops:
            groups.setdefault((op.rule.eth_src, op.rule.eth_dst), []).append(op)

        def watch_keys(ops: list[FlowOp]):
            ing = [o.rule for o in ops if o.rule.role == "ingress" and o.op_type == "DELETE"]
            egr = [o.rule for o in ops if o.rule.role == "egress" and o.op_type == "DELETE"]
            if len(ing) != 1 or len(egr) != 1:
                return None  # e.g. its ingress was retracted: no frozen count to compare
            return tuple(
                (r.switch, r.match_key(), self.rule_priority.get(r, self.FLOW_PRIORITY))
                for r in (ing[0], egr[0])
            )

        watched = {pair: k for pair, ops in groups.items() if (k := watch_keys(ops))}
        released: dict[tuple[str, str], tuple[float, str]] = {}

        def release(pair, how: str) -> None:
            for op in groups[pair]:
                self._send_rule_op(op.op_type, op.rule, op.idle_timeout)
            released[pair] = (time.time() - t_flip, how)

        polls = missing = 0
        excess: dict[int, int] = {}  # old egress - old ingress packets at release
        last: dict[tuple[str, str], tuple[int | None, int | None]] = {}
        # Each new egress count with the first reply that showed it: the packet that brought
        # the count there had left before that reply.
        egress_seen: dict[tuple[str, str], list[tuple[float, int]]] = {}
        first_ingress: dict[tuple[str, str], int] = {}
        ingress_moved: set[tuple[str, str]] = set()
        settle_at = t_flip + self.counter_settle
        while len(released) < len(watched) and time.time() < fallback_at:
            begin = time.time()
            pending = [p for p in watched if p not in released]
            counts = self._query_packet_counts({k[0] for p in pending for k in watched[p]})
            now = time.time()
            polls += 1
            for pair in pending:
                ing, egr = (counts.get(k) for k in watched[pair])
                last[pair] = (ing, egr)
                if ing is None or egr is None:
                    missing += 1
                    continue
                if first_ingress.setdefault(pair, ing) != ing:
                    ingress_moved.add(pair)
                seen = egress_seen.setdefault(pair, [])
                if not seen or seen[-1][1] != egr:
                    seen.append((now, egr))
                if now < settle_at or egr < ing:
                    continue
                reached = next(t for t, e in seen if e >= ing)
                if now - reached >= self.counter_guard:
                    excess[egr - ing] = excess.get(egr - ing, 0) + 1
                    release(pair, "counters")
            hub.sleep(max(0.0, self.counter_poll - (time.time() - begin)))
        if len(released) < len(groups):
            hub.sleep(max(0.0, fallback_at - time.time()))
        for pair in groups:
            if pair not in released:
                release(pair, "fallback")

        delays = sorted(t for t, how in released.values() if how == "counters")
        return {
            "pairs": len(groups),
            "watched_pairs": len(watched),
            "released_by_counters": len(delays),
            "released_by_fallback": len(groups) - len(delays),
            "release_after_flip_sec": {
                "min": round(delays[0], 3),
                "median": round(delays[len(delays) // 2], 3),
                "max": round(delays[-1], 3),
            } if delays else None,
            "settle_sec": self.counter_settle,
            "guard_sec": self.counter_guard,
            "polls": polls,
            "missing_counts": missing,
            # old ingress counts that still changed after the first read (stale at the flip)
            "ingress_changed_after_first_read": len(ingress_moved),
            "excess_at_release": {str(k): v for k, v in sorted(excess.items())},
            "released_with_traffic": sum(1 for p in released if last.get(p, (0, 0))[0]),
            # (old ingress, old egress) packets at the last read, for pairs that fell back
            "unbalanced": [
                [*pair, *last[pair]] for pair in groups
                if released[pair][1] == "fallback" and pair in last
            ][:20],
        }

    def _install_initial_config(self, cfg: Config) -> dict[str, int]:
        for sw in self.topo.switches:
            for rule in cfg.get(sw, frozenset()):
                self._send_rule_op("ADD", rule)
        self._barrier_all()
        return self._query_flow_counts()

    def _execute_plan(self, old_cfg: Config, new_cfg: Config, plan: UpdatePlan, step: int) -> dict:
        sim_res = simulate_update(old_cfg, new_cfg, plan)
        expected_final = {sw: len(new_cfg.get(sw, frozenset())) for sw in self.topo.switches}
        denoms = {
            sw: max(len(old_cfg.get(sw, frozenset())), len(new_cfg.get(sw, frozenset())))
            for sw in self.topo.switches
        }

        self.step_label = step
        self.phase_label = "start"
        first_sample = len(self.samples)
        errors_before, timeouts_before = self.of_errors, self.poll_timeouts
        boundary_samples = 0
        sent = {"ADD": 0, "ADD_ABOVE": 0, "MODIFY": 0, "DELETE": 0, "ARM": 0, "DELETE_BATCH": 0}

        def sample_boundary(phase: str) -> dict[str, int]:
            nonlocal boundary_samples
            boundary_samples += 1
            begin = time.time()
            result = self._query_flow_counts()
            self._record_sample(begin, step, phase, result)
            return result

        t_start = time.time()
        counts = sample_boundary("start")
        self.polling = self.poll_interval > 0
        poller = hub.spawn(self._poll_loop) if self.polling else None
        expired = True
        phase_times: dict[str, float] = {}
        t_flip = fallback_at = 0.0
        counter_report = None

        try:
            for i, phase in enumerate(plan.phases):
                self.phase_label = phase.name
                phase_begin = time.time()
                if phase.release_by_counters:
                    counter_report = self._release_by_counters(phase, t_flip, fallback_at)
                    for op in phase.ops:
                        sent[op.op_type] += 1
                    if phase.barrier:
                        self._barrier_all()
                    sample_boundary(phase.name)
                    phase_times[phase.name] = round(time.time() - phase_begin, 4)
                    continue
                prev_switch = None
                for op in phase.ops:
                    if self.switch_gap and prev_switch not in (None, op.rule.switch):
                        hub.sleep(self.switch_gap)
                    prev_switch = op.rule.switch
                    self._send_rule_op(op.op_type, op.rule, op.idle_timeout)
                    sent[op.op_type] += 1
                if phase.barrier:
                    self._barrier_all()
                if phase.name == "phase2_ingress":
                    t_flip = time.time()
                counts = sample_boundary(phase.name)
                wait = self.drain_sec * phase.drain if self.drain_sec > 0 else 0.0
                nxt = plan.phases[i + 1] if i + 1 < len(plan.phases) else None
                if nxt is not None and nxt.release_by_counters:
                    fallback_at = time.time() + wait  # the next phase waits, pair by pair
                elif wait > 0:
                    hub.sleep(wait)
                if phase.await_expiry:
                    expired = self._wait_for_expiry(expected_final)
                phase_times[phase.name] = round(time.time() - phase_begin, 4)
            t_end = time.time()
            counts = sample_boundary("end")
        finally:
            self.polling = False
            if poller is not None:
                hub.joinall([poller])

        samples = sorted(self.samples[first_sample:], key=lambda x: x["t"])
        peak_measured = {
            sw: max(smp["counts"][sw] for smp in samples) for sw in self.topo.switches
        }
        overheads = {
            sw: (peak_measured[sw] - denoms[sw]) / denoms[sw]
            for sw in self.topo.switches
            if denoms[sw]
        }

        def extra_rules(smp: dict) -> int:
            return sum(max(0, smp["counts"][sw] - denoms[sw]) for sw in self.topo.switches)

        rule_seconds = 0.0
        for a, b in zip(samples, samples[1:]):
            rule_seconds += (extra_rules(a) + extra_rules(b)) / 2 * (b["t"] - a["t"])
        for smp in samples:
            smp["extra_rules"] = extra_rules(smp)
            smp["max_overhead"] = max(
                (max(0, smp["counts"][sw] - denoms[sw]) / denoms[sw])
                for sw in self.topo.switches
                if denoms[sw]
            )

        install = sent["ADD"] + sent["ADD_ABOVE"] + sent["MODIFY"] + sent["ARM"]
        total = sum(sent.values())
        measured_max_oh = max(overheads.values()) if overheads else 0.0
        return {
            "old_version": plan.old_version,
            "new_version": plan.new_version,
            "sim_ops_install": sim_res.ops_install,
            "measured_ops_install": install,
            "sim_ops_total": sim_res.ops_total,
            "measured_ops_total": total,
            "sim_max_overhead_pct": round(sim_res.max_overhead * 100.0, 4),
            "measured_max_overhead_pct": round(measured_max_oh * 100.0, 4),
            "ops_exact_match": install == sim_res.ops_install and total == sim_res.ops_total,
            "peak_exact_match": peak_measured == sim_res.peak_rules,
            "final_count_exact_match": counts == expected_final,
            "messages": sent,
            "cleanup_messages": len(plan.phases[-1].ops) if len(plan.phases) > 1 else 0,
            "old_rules_expired": expired,
            "openflow_errors": self.of_errors - errors_before,
            "polled_samples": len(samples) - boundary_samples,
            "boundary_samples": boundary_samples,
            "poll_timeouts": self.poll_timeouts - timeouts_before,
            "t_start": t_start,
            "t_end": t_end,
            "duration_sec": round(t_end - t_start, 4),
            "phase_sec": phase_times,
            "extra_rule_seconds": round(rule_seconds, 2),
            "counter_release": counter_report,
        }

    def _write_timeseries(self, path: Path) -> None:
        samples = sorted(self.samples, key=lambda x: x["t"])
        t0 = samples[0]["t"]
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                ["t_sec", "reply_ms", "step", "phase", "total_rules", "extra_rules",
                 "max_overhead_pct", *self.topo.switches]
            )
            for smp in samples:
                writer.writerow(
                    [
                        round(smp["t"] - t0, 4),
                        round((smp["t_reply"] - smp["t"]) * 1000, 2),
                        smp["step"],
                        smp["phase"],
                        sum(smp["counts"].values()),
                        smp["extra_rules"],
                        round(smp["max_overhead"] * 100, 4),
                        *(smp["counts"][sw] for sw in self.topo.switches),
                    ]
                )

    def _sync_with_probes(self) -> None:
        if self.run_dir is None:
            return
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "c0_ready").touch()
        deadline = time.time() + 60.0
        while not (self.run_dir / "probe_ready").exists():
            if time.time() > deadline:
                raise TimeoutError("run_mininet.py did not report probe_ready")
            hub.sleep(0.1)

    def _run_experiment(self) -> None:
        try:
            hub.sleep(1.0)
            self._barrier_all()

            route_seq = generate_scenario_routes(
                self.topo, scenario=self.scenario, seed=self.seed, steps=2
            )
            configs = build_configs(self.topo, route_seq, self.strategy)

            self.logger.info(
                "Installing initial C0 (%s / %s / seed=%d)...",
                self.scale,
                self.scenario,
                self.seed,
            )
            c0_counts = self._install_initial_config(configs[0])
            expected_c0 = {sw: len(configs[0][sw]) for sw in self.topo.switches}
            c0_match = c0_counts == expected_c0
            self.logger.info("C0 installed. Exact count match: %s", c0_match)

            self._sync_with_probes()
            if self.init_wait_sec > 0:
                hub.sleep(self.init_wait_sec)

            step_reports = []
            for idx in range(len(configs) - 1):
                plan = build_plan(
                    configs, idx, self.strategy, self.cleanup, self.idle_timeout, self.seed
                )
                report = self._execute_plan(configs[idx], configs[idx + 1], plan, idx)
                step_reports.append(report)
                self.logger.info(
                    "Step C%d->C%d | Ops(sim=%d, real=%d) | MaxOH(sim=%.2f%%, real=%.2f%%) | peak_match=%s",
                    idx,
                    idx + 1,
                    report["sim_ops_total"],
                    report["measured_ops_total"],
                    report["sim_max_overhead_pct"],
                    report["measured_max_overhead_pct"],
                    report["peak_exact_match"],
                )

            all_passed = c0_match and self.of_errors == 0 and all(
                r["ops_exact_match"]
                and r["peak_exact_match"]
                and r["final_count_exact_match"]
                and r["old_rules_expired"]
                for r in step_reports
            )

            self.results_dir.mkdir(parents=True, exist_ok=True)
            tag = run_tag(self.scale, self.scenario, self.seed, self.strategy, self.cleanup)
            self._write_timeseries(self.results_dir / f"timeseries_{tag}.csv")
            out_path = self.results_dir / f"mininet_verify_{tag}.json"
            payload = {
                "scale": self.scale,
                "scenario": self.scenario,
                "seed": self.seed,
                "strategy": self.strategy,
                "cleanup": self.cleanup,
                "idle_timeout_sec": self.idle_timeout if self.cleanup.startswith("idle") else None,
                "drain_sec": self.drain_sec,
                "counter_settle_sec": self.counter_settle if self.cleanup == "counter" else None,
                "counter_guard_sec": self.counter_guard if self.cleanup == "counter" else None,
                "poll_interval_sec": self.poll_interval,
                "c0_exact_match": c0_match,
                "all_exact_match": all_passed,
                "openflow_errors": self.of_errors,
                "steps": step_reports,
            }
            # Atomic: run_mininet.py waits for this file to appear.
            tmp = out_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.rename(out_path)
            self.logger.info("Verification complete (all_exact_match=%s) -> %s", all_passed, out_path)
        except Exception:
            self.logger.exception("Experiment failed")
