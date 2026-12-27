"""
回测与画布回放单轮执行轨迹组装：按端口分页读取成员、按证券检索流向与单主体路径还原。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from contracts.backtest import ReplayCancelRecord, ReplayRoundSummary
from contracts.common import Page, PositionKey, Problem, Rejected, Security, Subject
from contracts.execution import BookedFill, Intent, Order, Plan, PlanningSkip
from contracts.formulas import FormulaSnapshot
from contracts.trace import RunStockTrace, StockTraceMatch, TraceNodeSummary, TracePlanningSkip, UnitTradeTrace
from contracts.watchlists import WatchlistDiff
from contracts.workflows import (
    Graph,
    Member,
    MemberTrace,
    MemberTraceHop,
    NodeResult,
    OpenOrdersNode,
    PortResult,
    PositionsNode,
    Run,
    SecuritiesNode,
    SourceNode,
    TriggerNode,
    WatchlistNode,
)
from scheduler.runner import PortDelivery

from .config import _node_display_name


@dataclass(frozen=True)
class _MemberRowEntry:
    node_id: str
    result_id: str
    port_id: str
    kind: Literal["delivered", "skipped"]
    member: Member


@dataclass
class RecordedRoundTrace:
    """
    回测或画布回放单个轮次的内存冻结追溯快照，支持按端口读取成员及按证券反查路径与交易证据。
    """

    summary: ReplayRoundSummary
    run: Run
    workflow_id: str
    revision_id: str
    graph: Graph
    formula_snapshots: tuple[FormulaSnapshot, ...]
    node_results: tuple[NodeResult, ...]
    port_deliveries: dict[tuple[str, str], PortDelivery]
    plans: tuple[Plan, ...]
    skips: tuple[tuple[Intent, PlanningSkip], ...]
    trace_skips: tuple[TracePlanningSkip, ...]
    order_ids: tuple[str, ...]
    cancels: tuple[ReplayCancelRecord, ...]
    watchlist_diffs: tuple[WatchlistDiff, ...]


def port_result_from_round(trace: RecordedRoundTrace, node_id: str, port_id: str) -> PortResult:
    """
    在给定单轮追溯快照中查询单个输出端口的执行结果摘要。
    """
    for nr in trace.node_results:
        if nr.node_id == node_id:
            for pr in nr.ports:
                if pr.port_id == port_id:
                    return pr
    raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))


def port_members_from_round(
    trace: RecordedRoundTrace,
    node_id: str,
    port_id: str,
    *,
    offset: int = 0,
    limit: int = 50,
    skipped: bool = False,
    fetched_at: datetime,
) -> Page[Member]:
    """
    在给定单轮追溯快照中分页查询单个输出端口交付或跳过的成员列表。
    """
    node_res = next((nr for nr in trace.node_results if nr.node_id == node_id), None)
    if node_res is None:
        raise Rejected(Problem("not_found", "未找到指定节点结果", node_id=node_id, port_id=port_id))

    port_exists = any(p.port_id == port_id for p in node_res.ports)
    if port_exists:
        target_port = port_id
    elif not node_res.ports and port_id in ("", "out"):
        target_port = ""
    else:
        raise Rejected(Problem("not_found", "未找到指定出口结果", node_id=node_id, port_id=port_id))

    delivery = trace.port_deliveries.get((node_id, target_port))
    items = (delivery.skipped if skipped else delivery.delivered) if delivery is not None else ()
    return Page(items[offset : offset + limit], len(items), fetched_at)


def build_member_path(
    trace: RecordedRoundTrace,
    results_by_node: Mapping[str, NodeResult],
    entries: Sequence[_MemberRowEntry],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[MemberTraceHop, ...], Subject | None]:
    """
    按工作流拓扑序还原单个主体在轮次内实际流转的节点集合、数据连线集合与逐节点求值跳点。
    """
    nodes_by_id = {n.node_id: n for n in trace.graph.nodes}
    incoming_data: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for edge in trace.graph.edges:
        if edge.kind == "data":
            incoming_data[edge.target_node_id].append((edge.source_node_id, edge.source_port_id))

    entries_by_node: dict[str, list[_MemberRowEntry]] = defaultdict(list)
    for entry in entries:
        entries_by_node[entry.node_id].append(entry)

    delivered_ports: set[tuple[str, str]] = set()
    visited_nodes: list[str] = []
    visited_set: set[str] = set()
    hops: list[MemberTraceHop] = []
    persisted_subject: Subject | None = None
    origin_configs = (
        SourceNode,
        PositionsNode,
        OpenOrdersNode,
        SecuritiesNode,
        WatchlistNode,
        TriggerNode,
    )

    for nid in trace.run.node_ids:
        node = nodes_by_id.get(nid)
        res = results_by_node.get(nid)
        node_entries = entries_by_node.get(nid)
        if node is None or res is None or not node_entries:
            continue
        delivered_rows = [item for item in node_entries if item.kind == "delivered"]
        skipped_rows = [item for item in node_entries if item.kind == "skipped"]
        if delivered_rows:
            chosen_rows = delivered_rows
        elif skipped_rows and (
            isinstance(node.config, origin_configs) or any(src in delivered_ports for src in incoming_data.get(nid, ()))
        ):
            chosen_rows = [skipped_rows[0]]
        else:
            continue

        visited_nodes.append(nid)
        visited_set.add(nid)
        node_name = _node_display_name(node)
        for item in chosen_rows:
            member = item.member
            if persisted_subject is None and member.security.name:
                persisted_subject = member.subject
            if item.kind == "delivered" and item.port_id:
                delivered_ports.add((nid, item.port_id))
            hops.append(
                MemberTraceHop(
                    node_id=nid,
                    node_kind=node.config.kind,
                    node_name=node_name,
                    result_id=item.result_id,
                    result_status=res.status,
                    port_id=item.port_id or None,
                    member_kind=item.kind,
                    matched_port_id=member.matched_port_id,
                    stop_reason=member.stop_reason,
                    evaluations=member.evaluations,
                    outputs=member.outputs,
                    snapshot_ids=res.snapshot_ids,
                    rank=member.rank,
                    score=member.score,
                    shares=member.shares,
                    strategy_hit_count=member.strategy_hit_count,
                    source_ids=member.source_ids,
                    holdings=member.holdings,
                    computed_fields=member.computed_fields,
                    unit_ids=member.unit_ids,
                    watchlist_snapshot=member.watchlist_snapshot,
                    order_event=member.order_event,
                    open_orders=member.open_orders,
                    cancel_actions=member.cancel_actions,
                    trade_restricted=member.trade_restricted,
                    problem=member.problem,
                )
            )

    edge_ids = tuple(
        edge.edge_id
        for edge in trace.graph.edges
        if edge.kind == "data"
        and (edge.source_node_id, edge.source_port_id) in delivered_ports
        and edge.target_node_id in visited_set
    )
    return tuple(visited_nodes), edge_ids, tuple(hops), persisted_subject


def trace_run_stock_from_round(
    trace: RecordedRoundTrace,
    query: str,
    *,
    find_order_for_plan: Callable[[str], Order | None],
    fills_for_order: Callable[[str], Sequence[BookedFill]],
    skip_targets: Sequence[tuple[tuple[str, Security], TracePlanningSkip]] | None = None,
    entry_name_override: str | None = None,
) -> RunStockTrace:
    """
    在给定单轮追溯快照中按证券代码或简称检索匹配证券的流向轨迹与各回测单元交易证据。
    """
    normalized = query.strip()
    if not normalized:
        raise Rejected(Problem("invalid", "请输入证券代码或简称进行追溯", field="query"))
    needle = normalized.lower()

    def matches_security(sec: Security) -> bool:
        if needle in sec.code.lower():
            return True
        if needle in f"{sec.market}.{sec.code}".lower() or needle in f"{sec.market}{sec.code}".lower():
            return True
        return bool(sec.name and needle in sec.name.lower())

    nodes_by_id = {n.node_id: n for n in trace.graph.nodes}
    results_by_node = {r.node_id: r for r in trace.node_results}
    securities_by_key: dict[tuple[str, str], Security] = {}

    def register_sec(sec: Security) -> tuple[str, str]:
        key = (sec.market, sec.code)
        existing = securities_by_key.get(key)
        if existing is None or (not existing.name and sec.name):
            securities_by_key[key] = sec
        return key

    entries_by_key: dict[tuple[str, str], list[_MemberRowEntry]] = defaultdict(list)
    for nr in trace.node_results:
        port_ids = tuple(p.port_id for p in nr.ports) if nr.ports else ("",)
        for pid in port_ids:
            delivery = trace.port_deliveries.get((nr.node_id, pid))
            if delivery is None:
                continue
            for m in delivery.delivered:
                k = register_sec(m.security)
                entries_by_key[k].append(_MemberRowEntry(nr.node_id, nr.result_id, pid, "delivered", m))
            for m in delivery.skipped:
                k = register_sec(m.security)
                entries_by_key[k].append(_MemberRowEntry(nr.node_id, nr.result_id, pid, "skipped", m))

    plans_by_key: dict[tuple[str, str], list[Plan]] = defaultdict(list)
    orders_by_key: dict[tuple[str, str], list[tuple[str, Order]]] = defaultdict(list)
    fills_by_key: dict[tuple[str, str], list[tuple[str, BookedFill]]] = defaultdict(list)
    skips_by_key: dict[tuple[str, str], list[tuple[str, TracePlanningSkip]]] = defaultdict(list)

    for plan in trace.plans:
        k = register_sec(plan.position.security)
        plans_by_key[k].append(plan)
        ord_obj = find_order_for_plan(plan.plan_id)
        if ord_obj is not None:
            orders_by_key[k].append((plan.position.unit_id, ord_obj))
            for bf in fills_for_order(ord_obj.order_id):
                fills_by_key[k].append((plan.position.unit_id, bf))

    if skip_targets is not None:
        for (uid, sec), tskip in skip_targets:
            k = register_sec(sec)
            skips_by_key[k].append((uid, tskip))
    else:
        for (intent, _), tskip in zip(trace.skips, trace.trace_skips, strict=True):
            k = register_sec(intent.position.security)
            skips_by_key[k].append((intent.position.unit_id, tskip))

    node_counts: list[TraceNodeSummary] = []
    for nid in trace.run.node_ids:
        res = results_by_node.get(nid)
        node = nodes_by_id.get(nid)
        if res is None or node is None:
            continue
        node_counts.append(
            TraceNodeSummary(
                node_id=nid,
                node_name=_node_display_name(node),
                node_kind=node.config.kind,
                result_id=res.result_id,
                status=res.status,
                input_total=res.input_total,
                total=res.total,
                skipped_total=res.skipped_total,
                ports=res.ports,
                set_stats=res.set_stats,
                inputs=res.inputs,
                snapshot_ids=res.snapshot_ids,
                problem=res.problem,
                submission_problem=res.submission_problem,
            )
        )

    matched_keys = [k for k, sec in sorted(securities_by_key.items()) if matches_security(sec)]
    matches: list[StockTraceMatch] = []
    for key in matched_keys:
        sec = securities_by_key[key]
        sec_entries = entries_by_key.get(key, ())
        visited_nodes, edge_ids, hops, _ = build_member_path(trace, results_by_node, sec_entries)

        u_plans: dict[str, list[Plan]] = defaultdict(list)
        u_skips: dict[str, list[TracePlanningSkip]] = defaultdict(list)
        u_orders: dict[str, list[Order]] = defaultdict(list)
        u_fills: dict[str, list[BookedFill]] = defaultdict(list)
        seen_uids: list[str] = []

        for p in plans_by_key.get(key, ()):
            if p.position.unit_id not in seen_uids:
                seen_uids.append(p.position.unit_id)
            u_plans[p.position.unit_id].append(p)
        for uid, tskip in skips_by_key.get(key, ()):
            if uid not in seen_uids:
                seen_uids.append(uid)
            u_skips[uid].append(tskip)
        for uid, ord_obj in orders_by_key.get(key, ()):
            if uid not in seen_uids:
                seen_uids.append(uid)
            u_orders[uid].append(ord_obj)
        for uid, bf in fills_by_key.get(key, ()):
            if uid not in seen_uids:
                seen_uids.append(uid)
            u_fills[uid].append(bf)

        unit_traces = tuple(
            UnitTradeTrace(
                unit_id=uid,
                environment="simulated",
                plans=tuple(u_plans[uid]),
                skips=tuple(u_skips[uid]),
                orders=tuple(u_orders[uid]),
                fills=tuple(u_fills[uid]),
            )
            for uid in seen_uids
        )
        matches.append(
            StockTraceMatch(
                security=sec,
                visited_node_ids=visited_nodes,
                traversed_edge_ids=edge_ids,
                hops=hops,
                units=unit_traces,
                protected=bool(unit_traces),
                has_member_details=bool(sec_entries),
            )
        )

    entry_node = nodes_by_id.get(trace.run.entry_id)
    entry_name = (
        entry_name_override
        if entry_name_override is not None
        else (_node_display_name(entry_node) if entry_node is not None else trace.run.entry_id)
    )
    return RunStockTrace(
        run_id=trace.run.run_id,
        workflow_id=trace.workflow_id,
        revision_id=trace.revision_id,
        entry_id=trace.run.entry_id,
        entry_name=entry_name,
        run_status=trace.run.status,
        started_at=trace.run.started_at,
        ended_at=trace.run.ended_at,
        query=normalized,
        detail_state="available" if matches else "empty",
        details_pruned=False,
        details_pruned_at=None,
        node_counts=tuple(node_counts),
        formula_snapshots=trace.formula_snapshots,
        matches=tuple(matches),
    )


def member_trace_from_round(trace: RecordedRoundTrace, run_id: str, subject: Subject) -> MemberTrace:
    """
    在给定单轮追溯快照中反查单个证券或持仓主体的逐节点求值轨迹。
    """
    results_by_node = {r.node_id: r for r in trace.node_results}
    target_sec = subject.security if isinstance(subject, PositionKey) else subject
    target_uid = subject.unit_id if isinstance(subject, PositionKey) else None

    entries: list[_MemberRowEntry] = []
    for nr in trace.node_results:
        port_ids = tuple(p.port_id for p in nr.ports) if nr.ports else ("",)
        for pid in port_ids:
            delivery = trace.port_deliveries.get((nr.node_id, pid))
            if delivery is None:
                continue
            kind_groups: tuple[tuple[Literal["delivered", "skipped"], tuple[Member, ...]], ...] = (
                ("delivered", delivery.delivered),
                ("skipped", delivery.skipped),
            )
            for kind_name, group in kind_groups:
                for m in group:
                    if m.security.market != target_sec.market or m.security.code != target_sec.code:
                        continue
                    if (
                        target_uid is not None
                        and isinstance(m.subject, PositionKey)
                        and m.subject.unit_id != target_uid
                    ):
                        continue
                    entries.append(
                        _MemberRowEntry(
                            nr.node_id,
                            nr.result_id,
                            pid,
                            kind_name,
                            m,
                        )
                    )

    visited_nodes, edge_ids, hops, persisted_subject = build_member_path(trace, results_by_node, entries)
    return MemberTrace(
        run_id=run_id,
        revision_id=trace.revision_id,
        subject=persisted_subject or subject,
        node_ids=visited_nodes,
        edge_ids=edge_ids,
        hops=hops,
    )
