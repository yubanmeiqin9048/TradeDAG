"""
同轮集合、筛选与排序；这些操作不读取外部服务，也不改变原输入成员。
"""

from collections.abc import Sequence
from dataclasses import replace
from math import fsum
from typing import Literal

from contracts.common import PositionKey, Subject
from contracts.formulas import FormulaSnapshot
from contracts.workflows import (
    ConditionEvaluation,
    ConditionGroup,
    ConditionNode,
    FormulaCondition,
    Member,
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


def _select_union_members(valid: list[Member], unknown: list[Member]) -> tuple[Member, list[Member], bool]:
    if not valid:
        return unknown[0], unknown, all(m.trade_restricted for m in unknown)
    eligible = [m for m in valid if not m.trade_restricted]
    if eligible:
        return eligible[0], eligible, False
    return valid[0], valid, True


def combine(c: SetNode, inputs: Sequence[tuple[str, tuple[Member, ...]]]) -> tuple[Member, ...]:
    """
    按确定存在、确定不存在、不可计算三种状态合并，不沿用分支评分。
    并集有确定成员即可保留；交集缺任一输入即排除；差集按 minuend（被减数）与 subtrahend（减数）端口区分角色，
    减数未知不能当不存在，连接次序不改变语义。

    :param c: 集合运算节点配置。
    :param inputs: 每条输入连线对应的 `(target_port_id, members)` 序列。
    :return: 按默认证券/持仓键有序返回的合并成员元组。
    """
    if not inputs:
        return ()
    groups = [(port_id, {m.subject: m for m in rows}) for port_id, rows in inputs]
    keys = set.union(*(set(g) for _, g in groups))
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
                merged = [primary, *unknown_subs]
            elif unknown_subs:
                chosen = replace(primary, problem=unknown_subs[0].problem)
                merged = [primary, *unknown_subs]
            else:
                chosen = primary
                merged = [primary]
            restricted = primary.trade_restricted
        else:
            matches = [g[key] for _, g in groups if key in g]
            valid = [m for m in matches if m.problem is None]
            unknown = [m for m in matches if m.problem is not None]
            if c.operation == "intersection":
                if len(matches) != len(groups):
                    continue
                chosen = unknown[0] if unknown else valid[0]
                merged = unknown if unknown else valid
                restricted = any(m.trade_restricted for m in matches)
            else:
                chosen, merged, restricted = _select_union_members(valid, unknown)
        rows.append(
            replace(
                chosen,
                source_ids=tuple(sorted({s for m in merged for s in m.source_ids})),
                outputs={k: v for m in merged for k, v in m.outputs.items()},
                evaluations=(),
                matched_port_id=None,
                stop_reason=None,
                score=None,
                rank=None,
                sort_node_id=None,
                subject=next((m.subject for m in merged if m.security.name), chosen.subject),
                trade_restricted=restricted,
            )
        )
    return tuple(rows)


def count_strategy_hits(groups: Sequence[tuple[Member, ...]]) -> tuple[Member, ...]:
    """
    按完整来源策略输入计数，同一证券的重复策略身份只计一次。
    """
    known: dict[Subject, Member] = {}
    unknown: dict[Subject, Member] = {}
    hits: dict[Subject, set[str]] = {}
    for group in groups:
        for member in group:
            target = known if member.problem is None else unknown
            previous = target.get(member.subject)
            if previous is None:
                target[member.subject] = member
            elif not previous.security.name and member.security.name:
                target[member.subject] = replace(previous, subject=member.subject)
            if member.problem is None:
                hits.setdefault(member.subject, set()).update(member.source_ids)
    result = []
    for subject in sorted(known.keys() | unknown.keys(), key=order_key):
        if subject in unknown:
            result.append(unknown[subject])
            continue
        sources = tuple(sorted(hits[subject]))
        result.append(replace(known[subject], source_ids=sources, source_strategy_hits=len(sources)))
    return tuple(result)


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
    node_id: str, c: SortNode, rows: tuple[Member, ...], snapshots: dict[str, FormulaSnapshot]
) -> tuple[Member, ...]:
    """
    全部成员共同决定归一化范围；单值项取中性值，逐条件排序没有综合分。
    """
    if not rows:
        return ()
    terms = [t for t in c.terms if t.weight]
    keys = [(snapshots[dump(t.use)].snapshot_id, t.use.outputs[0]) for t in terms]
    ranges = (
        [(min(m.outputs[k[0]][k[1]] for m in rows), max(m.outputs[k[0]][k[1]] for m in rows)) for k in keys]
        if c.method == "weighted"
        else []
    )
    largest = max(t.weight for t in terms)
    weights = [t.weight / largest for t in terms]
    records = []
    for m in rows:
        values = [m.outputs[k[0]][k[1]] for k in keys]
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
