"""
同轮集合、筛选与排序；这些操作不读取外部服务，也不改变原输入成员。
"""

from collections.abc import Sequence
from dataclasses import replace
from math import fsum

from contracts.common import PositionKey, Subject
from contracts.formulas import FormulaSnapshot
from contracts.workflows import Comparison, FormulaCondition, Member, RouteRule, SetNode, SortNode
from scheduler.store import dump


def order_key(subject: Subject) -> tuple[str, str, str]:
    """
    图中默认顺序为市场、代码、原单元。
    """
    if isinstance(subject, PositionKey):
        return subject.security.market, subject.security.code, subject.unit_id
    return subject.market, subject.code, ""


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
            elif valid:
                eligible = [m for m in valid if not m.trade_restricted]
                # 并集存在独立正常路径时保留其交易资格，不让异常路径污染或混入正常依据。
                chosen = eligible[0] if eligible else valid[0]
                merged = eligible if eligible else valid
                restricted = not eligible
            else:
                chosen = unknown[0]
                merged = unknown
                restricted = all(m.trade_restricted for m in unknown)
        rows.append(
            replace(
                chosen,
                source_ids=tuple(sorted({s for m in merged for s in m.source_ids})),
                outputs={k: v for m in merged for k, v in m.outputs.items()},
                conditions=(),
                score=None,
                rank=None,
                sort_node_id=None,
                name=next((m.name for m in merged if m.name), chosen.name),
                trade_restricted=restricted,
            )
        )
    return tuple(rows)


def _test(c: Comparison, value: float) -> bool:
    match c.operator:
        case "eq":
            return value == c.threshold
        case "ne":
            return value != c.threshold
        case "gt":
            return value > c.threshold
        case "ge":
            return value >= c.threshold
        case "lt":
            return value < c.threshold
        case "le":
            return value <= c.threshold
        case "between":
            return c.upper is not None and c.threshold <= value <= c.upper


def evaluate_rule(
    rule: RouteRule,
    rows: tuple[Member, ...],
    snapshots: dict[str, FormulaSnapshot],
    matched: dict[tuple[Subject, str], bool],
    *,
    real_flags: Sequence[bool] | None = None,
    lifted_other: set[Subject] | None = None,
) -> tuple[tuple[Member, ...], tuple[Member, ...]]:
    """
    对当前尚未归属的有效成员逐项评估单条规则，按原顺序拆分为明确满足与明确不满足两组。
    当传入 `real_flags`（各条件是否依赖真实数据而非纯常量）时，仅在独立真实条件实际决定命中或否决时
    才允许解除受限成员的交易资格限制。

    :param rule: 当前评估的条件分流规则。
    :param rows: 尚未命中前序规则且非不可计算的有效成员元组。
    :param snapshots: 本轮公式引用规范键到公式快照的映射。
    :param matched: 仅筛选公式的 `(subject, snapshot_id) -> bool` 匹配结果映射。
    :param real_flags: 与 `rule.conditions` 一一对应的非纯常量标记；省略时默认均视为有效条件。
    :param lifted_other: 可选输出集合，记录本规则由真实条件明确否决从而允许在兜底「其他」解除受限的成员主体。
    :return: `(明确满足本规则的成员元组, 明确不满足本规则的成员元组)`。
    """
    bindings = [
        (item, snapshots[dump(item.use)].snapshot_id if isinstance(item, FormulaCondition) else None)
        for item in rule.conditions
    ]
    flags = tuple(real_flags) if real_flags is not None else tuple(True for _ in rule.conditions)
    passes = all if rule.combine == "all" else any
    passed: list[Member] = []
    unmatched: list[Member] = []
    for m in rows:
        checks = []
        for item, snapshot_id in bindings:
            if isinstance(item, FormulaCondition):
                assert snapshot_id is not None
                if item.use.outputs:
                    values = m.outputs[snapshot_id]
                    matches = [_test(item.comparisons[name], values[name]) for name in item.use.outputs]
                    checks.append(all(matches) if item.combine == "all" else any(matches))
                else:
                    checks.append(matched[m.subject, snapshot_id])
            else:
                value = m.rank if item.value == "rank" else m.score
                # 图校验保证路径上已有可用的排名或评分。
                assert value is not None
                checks.append(_test(item.comparison, value))
        if passes(checks):
            lifted = (
                any(flags)
                if rule.combine == "all"
                else any(flag and ok for flag, ok in zip(flags, checks, strict=True))
            )
            restricted = m.trade_restricted and not lifted
            passed.append(replace(m, conditions=tuple(checks), trade_restricted=restricted))
        else:
            if lifted_other is not None:
                false_is_real = (
                    any(flags)
                    if rule.combine == "any"
                    else any(flag and not ok for flag, ok in zip(flags, checks, strict=True))
                )
                if false_is_real:
                    lifted_other.add(m.subject)
            unmatched.append(replace(m, conditions=tuple(checks)))
    return tuple(passed), tuple(unmatched)


def _fraction(x: float, lo: float, hi: float) -> float:
    if hi == lo:
        return 0.5
    return (x - lo) / (hi - lo)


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
            # 越小越好直接用 (max-x)/(max-min)，不能用 1 减已舍入的比值。
            fractions = (
                _fraction(v, lo, hi) if t.direction == "descending" else _fraction(-v, -hi, -lo)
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
