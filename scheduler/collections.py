"""
同轮集合、筛选与排序；这些操作不读取外部服务，也不改变原输入成员。
"""

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import replace
from math import fsum
from typing import Literal

from contracts.common import PositionKey, Security, Subject
from contracts.formulas import FormulaSnapshot
from contracts.workflows import (
    ComputedValue,
    ConditionEvaluation,
    ConditionGroup,
    ConditionNode,
    FormulaCondition,
    Member,
    MemberHolding,
    MemberOpenOrder,
    SetNode,
    SortNode,
)
from scheduler.store import dump


def order_key(subject: Subject) -> tuple[str, str, str]:
    """
    图中默认顺序为市场、代码、原单元。
    """
    if isinstance(subject, PositionKey):
        return subject.security.market, subject.security.code, subject.unit_id
    return subject.market, subject.code, ""


def _merge_holdings(members: Sequence[Member]) -> tuple[MemberHolding, ...]:
    by_unit: dict[str, MemberHolding] = {}
    for member in members:
        for holding in member.holdings:
            by_unit.setdefault(holding.unit_id, holding)
    return tuple(by_unit[uid] for uid in sorted(by_unit))


def _merge_open_orders(members: Sequence[Member]) -> tuple[MemberOpenOrder, ...]:
    by_order: dict[str, MemberOpenOrder] = {}
    for member in members:
        for order in member.open_orders:
            by_order.setdefault(order.order_id, order)
    return tuple(by_order[oid] for oid in sorted(by_order))


def _merge_computed_fields(members: Sequence[Member]) -> tuple[ComputedValue, ...]:
    by_key: dict[tuple[str, str], ComputedValue] = {}
    for member in members:
        for item in member.computed_fields:
            by_key.setdefault((item.source_node_id, item.name), item)
    return tuple(by_key[key] for key in sorted(by_key))


def _merge_watchlist_snapshot(members: Sequence[Member]):
    for member in members:
        if member.watchlist_snapshot is not None:
            return member.watchlist_snapshot
    return None


def _merge_order_event(members: Sequence[Member]):
    for member in members:
        if member.order_event is not None:
            return member.order_event
    return None


def _index_by_security(rows: tuple[Member, ...]) -> dict[Security, Member]:
    indexed: dict[Security, Member] = {}
    for member in rows:
        sec = member.security
        prev = indexed.get(sec)
        if prev is None:
            indexed[sec] = member
            continue
        if prev.problem is not None and member.problem is None:
            indexed[sec] = member
            continue
        if prev.problem is None and member.problem is not None:
            continue
        holdings = _merge_holdings((prev, member))
        open_orders = _merge_open_orders((prev, member))
        computed = _merge_computed_fields((prev, member))
        wl_snap = _merge_watchlist_snapshot((prev, member))
        ord_evt = _merge_order_event((prev, member))
        merged_units = tuple(
            sorted(
                set(prev.unit_ids)
                | set(member.unit_ids)
                | {h.unit_id for h in holdings}
                | {o.unit_id for o in open_orders}
            )
        )
        indexed[sec] = replace(
            prev,
            subject=replace(sec, name=prev.security.name or member.security.name),
            source_ids=tuple(sorted(set(prev.source_ids) | set(member.source_ids))),
            holdings=holdings,
            open_orders=open_orders,
            computed_fields=computed,
            unit_ids=merged_units,
            watchlist_snapshot=wl_snap,
            order_event=ord_evt,
            shares=sum(h.shares for h in holdings) if holdings else prev.shares,
            trade_restricted=prev.trade_restricted and member.trade_restricted,
        )
    return indexed


def _select_union_members(valid: list[Member], unknown: list[Member]) -> tuple[Member, list[Member], bool]:
    if not valid:
        return unknown[0], unknown, all(m.trade_restricted for m in unknown)
    eligible = [m for m in valid if not m.trade_restricted]
    if eligible:
        return eligible[0], eligible, False
    return valid[0], valid, True


def combine(
    c: SetNode,
    inputs: Sequence[tuple[str, tuple[Member, ...]]],
    *,
    source_snapshots: Mapping[str, AbstractSet[Security]] | None = None,
    required_sources: AbstractSet[str] = frozenset(),
) -> tuple[Member, ...]:
    """
    按市场和证券代码匹配并合并统一股票集合，区分确定存在、确定不存在、不可计算三种状态，不沿用分支评分与名次。
    并集与交集按完整原始来源快照自动统计去重后的来源策略命中数，缺少必要快照时置空；跨分支的同一单元持仓只保留一次。
    差集按 minuend（保留名单）与 subtrahend（排除名单）端口区分角色，减数未知不能当不存在，连接次序不改变语义。

    :param c: 集合运算节点配置。
    :param inputs: 每条输入连线对应的 `(target_port_id, members)` 序列。
    :param source_snapshots: 本轮各选股来源策略的完整原始证券快照映射（`plugin_id/strategy_id -> frozenset[Security]`）。
    :param required_sources: 上游参与集合运算的不同选股来源策略集合。
    :return: 按市场和代码有序返回的合并成员元组。
    """
    if not inputs:
        return ()
    groups = [(port_id, _index_by_security(rows)) for port_id, rows in inputs]
    keys = set.union(*(set(g) for _, g in groups))
    snapshots_complete = (
        bool(required_sources)
        and source_snapshots is not None
        and all(ref in source_snapshots for ref in required_sources)
    )
    rows = []
    for key in sorted(keys, key=order_key):
        if c.operation == "difference":
            minuends = [g[key] for port_id, g in groups if port_id == "minuend" and key in g]
            subtrahends = [g[key] for port_id, g in groups if port_id == "subtrahend" and key in g]
            if not minuends or any(m.problem is None for m in subtrahends):
                continue
            primary = minuends[0]
            unknown_subs = [m for m in subtrahends if m.problem is not None]
            if primary.problem is not None:
                chosen = primary
            elif unknown_subs:
                chosen = replace(primary, problem=unknown_subs[0].problem)
            else:
                chosen = primary
            holdings = _merge_holdings((primary,))
            open_orders = _merge_open_orders((primary,))
            computed = _merge_computed_fields((primary,))
            wl_snap = _merge_watchlist_snapshot((primary,))
            ord_evt = _merge_order_event((primary,))
            unit_ids_out = primary.unit_ids or tuple(
                sorted({h.unit_id for h in holdings} | {o.unit_id for o in open_orders})
            )
            source_ids = primary.source_ids
            hit_count = primary.strategy_hit_count if chosen.problem is None else None
            restricted = primary.trade_restricted
            subject: Subject = primary.security
            outputs = dict(primary.outputs)
        else:
            matches = [g[key] for _, g in groups if key in g]
            valid = [m for m in matches if m.problem is None]
            unknown = [m for m in matches if m.problem is not None]
            if c.operation == "intersection":
                if len(matches) != len(groups):
                    continue
                chosen = unknown[0] if unknown else valid[0]
                merged = matches if unknown else valid
                restricted = any(m.trade_restricted for m in matches)
                attr_members = merged
            else:
                chosen, merged, restricted = _select_union_members(valid, unknown)
                attr_members = merged
            holdings = _merge_holdings(attr_members)
            open_orders = _merge_open_orders(attr_members)
            computed = _merge_computed_fields(attr_members)
            wl_snap = _merge_watchlist_snapshot(attr_members)
            ord_evt = _merge_order_event(attr_members)
            unit_ids_out = tuple(
                sorted(
                    {uid for m in attr_members for uid in m.unit_ids}
                    | {h.unit_id for h in holdings}
                    | {o.unit_id for o in open_orders}
                )
            )
            all_sources = {s for m in attr_members for s in m.source_ids}
            if chosen.problem is not None:
                hit_count = None
            elif required_sources:
                if snapshots_complete and source_snapshots is not None:
                    hit_sources = tuple(sorted(ref for ref in required_sources if key in source_snapshots[ref]))
                    hit_count = len(hit_sources)
                    all_sources.update(hit_sources)
                else:
                    hit_count = None
            else:
                hit_count = None
            source_ids = tuple(sorted(all_sources))
            subject = next((m.security for m in attr_members if m.security.name), key)
            outputs = {k: v for m in merged for k, v in m.outputs.items()}
        rows.append(
            replace(
                chosen,
                subject=subject,
                source_ids=source_ids,
                holdings=holdings,
                open_orders=open_orders,
                computed_fields=computed,
                unit_ids=unit_ids_out,
                watchlist_snapshot=wl_snap,
                order_event=ord_evt,
                shares=sum(h.shares for h in holdings) if holdings else None,
                strategy_hit_count=hit_count,
                outputs=outputs,
                evaluations=(),
                matched_port_id=None,
                stop_reason=None,
                score=None,
                rank=None,
                sort_node_id=None,
                trade_restricted=restricted,
            )
        )
    return tuple(rows)


def compare_value(
    operator: Literal["eq", "ne", "gt", "ge", "lt", "le", "between"],
    left: float,
    right: float,
    upper: float | None = None,
) -> bool:
    """
    按单个数值比较运算符判断左侧实测值是否满足右侧（或闭区间 [right, upper]）要求。

    :param operator: 比较运算符。
    :param left: 左侧有限数值。
    :param right: 右侧有限数值，或闭区间下限。
    :param upper: 闭区间上限；仅 between 使用，当 right > upper 时返回 False。
    :return: 满足返回 True，否则返回 False。
    """
    match operator:
        case "eq":
            return left == right
        case "ne":
            return left != right
        case "gt":
            return left > right
        case "ge":
            return left >= right
        case "lt":
            return left < right
        case "le":
            return left <= right
        case "between":
            return upper is not None and right <= left <= upper


def not_evaluated_tree(node: ConditionNode) -> ConditionEvaluation:
    """
    构造与条件节点结构同构、全部标记为未求值（not_evaluated）的求值树快照。

    :param node: 条件组或叶子条件配置。
    :return: 全部状态为 not_evaluated 的求值节点。
    """
    if isinstance(node, ConditionGroup):
        return ConditionEvaluation(
            kind="group",
            status="not_evaluated",
            combine=node.combine,
            items=tuple(not_evaluated_tree(item) for item in node.items),
        )
    if isinstance(node, FormulaCondition):
        return ConditionEvaluation(
            kind="formula",
            status="not_evaluated",
            combine=node.combine,
            outputs={name: "not_evaluated" for name in node.use.outputs},
        )
    return ConditionEvaluation(kind=node.kind, status="not_evaluated")


def _fraction(x: float, lo: float, hi: float) -> float:
    if hi == lo:
        return 0.5
    return (x - lo) / (hi - lo)


def _direction_fraction(value: float, lo: float, hi: float, direction: str) -> float:
    if direction == "descending":
        return _fraction(value, lo, hi)
    return _fraction(-value, -hi, -lo)


def rank(
    node_id: str,
    c: SortNode,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    *,
    term_values: Mapping[Subject, Sequence[float]] | None = None,
) -> tuple[Member, ...]:
    """
    全部成员共同决定归一化范围；单值项取中性值，逐条件排序没有综合分。
    """
    if not rows:
        return ()
    terms = [t for t in c.terms if t.weight]
    if term_values is None:
        keys = [(snapshots[dump(t.use)].snapshot_id, t.use.outputs[0]) for t in terms if t.use is not None]
        values_by_subject: dict[Subject, list[float]] = {m.subject: [m.outputs[k[0]][k[1]] for k in keys] for m in rows}
    else:
        values_by_subject = {m.subject: list(term_values[m.subject]) for m in rows}
    ranges = (
        [
            (min(values_by_subject[m.subject][i] for m in rows), max(values_by_subject[m.subject][i] for m in rows))
            for i in range(len(terms))
        ]
        if c.method == "weighted"
        else []
    )
    largest = max(t.weight for t in terms)
    weights = [t.weight / largest for t in terms]
    records = []
    for m in rows:
        values = values_by_subject[m.subject]
        score = None
        if c.method == "weighted":
            fractions = (
                _direction_fraction(v, lo, hi, t.direction)
                for v, (lo, hi), t in zip(values, ranges, terms, strict=True)
            )
            score = 100 * fsum(w * f for w, f in zip(weights, fractions, strict=True)) / fsum(weights)
            order = (-score,)
        else:
            order = tuple(-v if t.direction == "descending" else v for t, v in zip(terms, values, strict=True))
            if c.method == "single":
                score = values[0]
        records.append((order, order_key(m.subject), replace(m, score=score, sort_node_id=node_id)))
    records.sort(key=lambda r: (r[0], r[1]))
    return tuple(replace(record[2], rank=i) for i, record in enumerate(records, 1))
