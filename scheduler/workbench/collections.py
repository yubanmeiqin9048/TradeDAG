"""
同轮集合、筛选与排序；这些操作不读取外部服务，也不改变原输入成员。
"""

from dataclasses import replace
from math import fsum, isfinite

from contracts.workbench.common import PositionKey, Subject
from contracts.workbench.formulas import FormulaSnapshot, FormulaUse
from contracts.workbench.workflows import Condition, FilterNode, Member, SetNode, SortNode
from scheduler.workbench.store import dump


def order_key(subject: Subject) -> tuple[str, str, str]:
    """
    图中默认顺序为市场、代码、原单元。
    """
    if isinstance(subject, PositionKey):
        return subject.security.market, subject.security.code, subject.unit_id
    return subject.market, subject.code, ""


def combine(c: SetNode, inputs: dict[str, tuple[Member, ...]]) -> tuple[Member, ...]:
    """
    合并重复身份的来源和输出，不累加同一持仓数量，不沿用分支评分。
    """
    groups = {key: {m.subject: m for m in rows} for key, rows in inputs.items()}
    sets = [set(g) for g in groups.values()]
    if c.operation == "difference":
        keys = set(groups[c.primary_node_id or ""]).difference(
            *(g for k, g in groups.items() if k != c.primary_node_id)
        )
    elif c.operation == "intersection":
        keys = set.intersection(*sets)
    else:
        keys = set.union(*sets)
    rows = []
    for key in sorted(keys, key=order_key):
        matches = [g[key] for g in groups.values() if key in g]
        rows.append(
            replace(
                matches[0],
                source_ids=tuple(sorted({s for m in matches for s in m.source_ids})),
                outputs={k: v for m in matches for k, v in m.outputs.items()},
                conditions=(),
                score=None,
                rank=None,
                sort_node_id=None,
            )
        )
    return tuple(rows)


def _test(c: Condition, value: float) -> bool:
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


def evaluate_conditions(
    c: FilterNode, rows: tuple[Member, ...], snapshots: dict[str, FormulaSnapshot]
) -> tuple[Member, ...]:
    """
    判断全部条件再合取或析取；不可计算不是条件为假。
    """
    result = []
    for m in rows:
        checks = []
        for item in c.conditions:
            if isinstance(item.value, FormulaUse):
                value = m.outputs[snapshots[dump(item.value)].snapshot_id]
            else:
                value = m.rank if item.value == "rank" else m.score
            # analyze 已保证 rank/score 在本路径可用；为空属于不变量破坏，不能以 -O 下消失的 assert 守护。
            if value is None:
                raise RuntimeError("筛选条件引用的排名或评分不可用")
            checks.append(_test(item, value))
        result.append(replace(m, conditions=tuple(checks)))
    return tuple(result)


def _fraction(x: float, lo: float, hi: float) -> float:
    if hi == lo:
        return 0.5
    if not isfinite(hi - lo):
        return (x / 2 - lo / 2) / (hi / 2 - lo / 2)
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
    keys = [snapshots[dump(t.use)].snapshot_id for t in terms]
    ranges = (
        [(min(m.outputs[k] for m in rows), max(m.outputs[k] for m in rows)) for k in keys]
        if c.method == "weighted"
        else []
    )
    largest = max(t.weight for t in terms)
    weights = [t.weight / largest for t in terms]
    records = []
    for m in rows:
        values = [m.outputs[k] for k in keys]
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
