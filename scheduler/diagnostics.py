"""
对条件分流规则执行确定性区间代数与静态非阻断诊断：识别简单区间矛盾、重复规则与同因子同参数确定遮蔽。
"""

import json
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from math import inf, isfinite
from types import MappingProxyType
from typing import Literal

from pydantic_core import to_jsonable_python

from contracts.formulas import (
    ConstantValue,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaUse,
    SetStatValue,
    ValueSpec,
)
from contracts.workflows import (
    CompareCondition,
    Comparison,
    ConditionNode,
    FormulaCondition,
    Graph,
    GraphWarning,
    RouteNode,
    RouteRule,
)

_FLIP_OPERATOR: dict[str, str] = {
    "eq": "eq",
    "ne": "ne",
    "gt": "lt",
    "ge": "le",
    "lt": "gt",
    "le": "ge",
}


@dataclass(frozen=True)
class _Interval:
    lo: float
    lo_inc: bool
    hi: float
    hi_inc: bool


_EMPTY_SIGNAL_OUTPUTS: Mapping[str, AbstractSet[str]] = MappingProxyType({})
_SIGNAL_DOMAIN: tuple[_Interval, ...] = (
    _Interval(0.0, True, 0.0, True),
    _Interval(1.0, True, 1.0, True),
)


@dataclass(frozen=True)
class _IntervalAtom:
    operand_key: str
    intervals: tuple[_Interval, ...]


@dataclass(frozen=True)
class _OpaqueAtom:
    canonical_key: str


@dataclass(frozen=True)
class _GroupNode:
    combine: Literal["all", "any"]
    items: tuple[_NormNode, ...]


type _NormNode = _IntervalAtom | _OpaqueAtom | _GroupNode


def _norm_float(value: float) -> float:
    v = float(value)
    return 0.0 if v == 0.0 else v


def _interval_non_empty(iv: _Interval) -> bool:
    return iv.lo < iv.hi or (iv.lo == iv.hi and iv.lo_inc and iv.hi_inc)


def _normalize_intervals(items: list[_Interval] | tuple[_Interval, ...]) -> tuple[_Interval, ...]:
    valid = [iv for iv in items if _interval_non_empty(iv)]
    if not valid:
        return ()
    valid.sort(key=lambda iv: (iv.lo, not iv.lo_inc, iv.hi, not iv.hi_inc))
    merged: list[_Interval] = [valid[0]]
    for nxt in valid[1:]:
        cur = merged[-1]
        if cur.hi > nxt.lo or (cur.hi == nxt.lo and (cur.hi_inc or nxt.lo_inc)):
            if nxt.hi > cur.hi:
                hi, hi_inc = nxt.hi, nxt.hi_inc
            elif nxt.hi == cur.hi:
                hi, hi_inc = cur.hi, cur.hi_inc or nxt.hi_inc
            else:
                hi, hi_inc = cur.hi, cur.hi_inc
            merged[-1] = _Interval(cur.lo, cur.lo_inc, hi, hi_inc)
        else:
            merged.append(nxt)
    return tuple(merged)


def _intersect_intervals(a: tuple[_Interval, ...], b: tuple[_Interval, ...]) -> tuple[_Interval, ...]:
    result: list[_Interval] = []
    for ia in a:
        for ib in b:
            if ia.lo > ib.lo:
                lo, lo_inc = ia.lo, ia.lo_inc
            elif ib.lo > ia.lo:
                lo, lo_inc = ib.lo, ib.lo_inc
            else:
                lo, lo_inc = ia.lo, ia.lo_inc and ib.lo_inc
            if ia.hi < ib.hi:
                hi, hi_inc = ia.hi, ia.hi_inc
            elif ib.hi < ia.hi:
                hi, hi_inc = ib.hi, ib.hi_inc
            else:
                hi, hi_inc = ia.hi, ia.hi_inc and ib.hi_inc
            iv = _Interval(lo, lo_inc, hi, hi_inc)
            if _interval_non_empty(iv):
                result.append(iv)
    return _normalize_intervals(result)


def _union_intervals(a: tuple[_Interval, ...], b: tuple[_Interval, ...]) -> tuple[_Interval, ...]:
    return _normalize_intervals((*a, *b))


def _interval_contains(sup: _Interval, sub: _Interval) -> bool:
    lo_ok = sup.lo < sub.lo or (sup.lo == sub.lo and (sup.lo_inc or not sub.lo_inc))
    hi_ok = sub.hi < sup.hi or (sub.hi == sup.hi and (sup.hi_inc or not sub.hi_inc))
    return lo_ok and hi_ok


def _is_subset_intervals(sub: tuple[_Interval, ...], sup: tuple[_Interval, ...]) -> bool:
    return all(any(_interval_contains(b, a) for b in sup) for a in sub)


def _intervals_from_constant_comparison(
    operator: str, threshold: float, upper: float | None
) -> tuple[_Interval, ...] | None:
    if not isfinite(threshold):
        return None
    t = _norm_float(threshold)
    if operator == "eq":
        return (_Interval(t, True, t, True),)
    if operator == "ne":
        return (_Interval(-inf, False, t, False), _Interval(t, False, inf, False))
    if operator == "gt":
        return (_Interval(t, False, inf, False),)
    if operator == "ge":
        return (_Interval(t, True, inf, False),)
    if operator == "lt":
        return (_Interval(-inf, False, t, False),)
    if operator == "le":
        return (_Interval(-inf, False, t, True),)
    if operator == "between":
        if upper is None or not isfinite(upper):
            return None
        u = _norm_float(upper)
        if u < t:
            return None
        return (_Interval(t, True, u, True),)
    return None


def _norm_param_value(v: float | ValueSpec) -> object:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return _norm_float(float(v))
    if isinstance(v, ConstantValue):
        return _norm_float(v.value)
    return to_jsonable_python(v)


def _canonical_formula_operand_key(use: FormulaUse, output: str | None) -> str:
    params = sorted((k, _norm_param_value(v)) for k, v in use.parameters.items())
    inputs = [
        use.inputs.period,
        use.inputs.adjustment,
        bool(use.inputs.include_in_progress),
        int(use.inputs.window),
    ]
    sec = [use.security.market, use.security.code] if use.security is not None else None
    return json.dumps(
        ["formula", use.formula_id, output, params, inputs, sec], ensure_ascii=False, separators=(",", ":")
    )


def _canonical_operand_key(op: ValueSpec) -> str | None:
    if isinstance(op, ConstantValue):
        if not isfinite(op.value):
            return None
        return json.dumps(["const", _norm_float(op.value)], ensure_ascii=False, separators=(",", ":"))
    if isinstance(op, FieldRefValue):
        return json.dumps(
            ["field", to_jsonable_python(op)],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    if isinstance(op, ExpressionValue):
        if not op.text.strip():
            return None
        return json.dumps(
            ["expr", to_jsonable_python(op)],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    if isinstance(op, SetStatValue):
        return json.dumps(
            ["set_stat", to_jsonable_python(op)],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    if not op.use.formula_id.strip():
        return None
    if op.output is not None and not op.output.strip():
        return None
    return _canonical_formula_operand_key(
        replace(op.use, security=op.security or op.use.security),
        op.output,
    )


def _is_signal_operand(op: ValueSpec, signal_outputs: Mapping[str, AbstractSet[str]]) -> bool:
    if not isinstance(op, FormulaOutputValue):
        return False
    return op.output is None or op.output in signal_outputs.get(op.use.formula_id, ())


def _normalize_single_comparison(
    left: ValueSpec,
    comparison: Comparison,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_SIGNAL_OUTPUTS,
) -> _NormNode | None:
    if (
        not isinstance(left, ConstantValue)
        and isinstance(comparison.threshold, ConstantValue)
        and (comparison.operator != "between" or isinstance(comparison.upper, ConstantValue))
    ):
        op_key = _canonical_operand_key(left)
        if op_key is None:
            return None
        upper_val = comparison.upper.value if isinstance(comparison.upper, ConstantValue) else None
        intervals = _intervals_from_constant_comparison(comparison.operator, comparison.threshold.value, upper_val)
        if intervals is None:
            return None
        if _is_signal_operand(left, signal_outputs):
            intervals = _intersect_intervals(intervals, _SIGNAL_DOMAIN)
        return _IntervalAtom(op_key, intervals)
    if (
        isinstance(left, ConstantValue)
        and comparison.operator != "between"
        and not isinstance(comparison.threshold, ConstantValue)
    ):
        op_key = _canonical_operand_key(comparison.threshold)
        if op_key is None:
            return None
        flipped = _FLIP_OPERATOR[comparison.operator]
        intervals = _intervals_from_constant_comparison(flipped, left.value, None)
        if intervals is None:
            return None
        if _is_signal_operand(comparison.threshold, signal_outputs):
            intervals = _intersect_intervals(intervals, _SIGNAL_DOMAIN)
        return _IntervalAtom(op_key, intervals)

    lk = _canonical_operand_key(left)
    rk = _canonical_operand_key(comparison.threshold)
    if lk is None or rk is None:
        return None
    if comparison.operator == "between":
        if comparison.upper is None:
            return None
        uk = _canonical_operand_key(comparison.upper)
        if uk is None:
            return None
        return _OpaqueAtom(json.dumps(["between", lk, rk, uk], ensure_ascii=False, separators=(",", ":")))
    op = comparison.operator
    if op in ("eq", "ne") and rk < lk:
        lk, rk = rk, lk
    elif op in ("lt", "le"):
        lk, rk, op = rk, lk, _FLIP_OPERATOR[op]
    return _OpaqueAtom(json.dumps([op, lk, rk], ensure_ascii=False, separators=(",", ":")))


def _combine_nodes(
    combine: Literal["all", "any"],
    children: list[_NormNode],
    contradictions: list[str],
) -> _NormNode:
    flat: list[_NormNode] = []
    for child in children:
        if isinstance(child, _GroupNode) and child.combine == combine:
            flat.extend(child.items)
        else:
            flat.append(child)

    interval_by_key: dict[str, tuple[_Interval, ...]] = {}
    interval_order: list[str] = []
    others: list[_NormNode] = []
    for item in flat:
        if isinstance(item, _IntervalAtom):
            if item.operand_key not in interval_by_key:
                interval_by_key[item.operand_key] = item.intervals
                interval_order.append(item.operand_key)
            else:
                prev = interval_by_key[item.operand_key]
                merged = (
                    _intersect_intervals(prev, item.intervals)
                    if combine == "all"
                    else _union_intervals(prev, item.intervals)
                )
                interval_by_key[item.operand_key] = merged
                if combine == "all" and not merged:
                    contradictions.append(item.operand_key)
        else:
            others.append(item)

    dedup_others: list[_NormNode] = []
    seen_keys: set[str] = set()
    for item in others:
        k = _norm_canonical_key(item)
        if k not in seen_keys:
            seen_keys.add(k)
            dedup_others.append(item)

    merged_items: list[_NormNode] = [_IntervalAtom(k, interval_by_key[k]) for k in interval_order]
    merged_items.extend(dedup_others)
    if len(merged_items) == 1:
        return merged_items[0]
    return _GroupNode(combine, tuple(merged_items))


def _normalize_condition_node(
    node: ConditionNode,
    contradictions: list[str],
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_SIGNAL_OUTPUTS,
) -> _NormNode | None:
    if isinstance(node, CompareCondition):
        return _normalize_single_comparison(node.left, node.comparison, signal_outputs)
    if isinstance(node, FormulaCondition):
        if not node.use.formula_id.strip():
            return None
        if not node.use.outputs:
            params = sorted((k, _norm_param_value(v)) for k, v in node.use.parameters.items())
            inputs = [
                node.use.inputs.period,
                node.use.inputs.adjustment,
                bool(node.use.inputs.include_in_progress),
                int(node.use.inputs.window),
            ]
            sec = [node.use.security.market, node.use.security.code] if node.use.security is not None else None
            key = json.dumps(
                ["filter", node.use.formula_id, params, inputs, sec], ensure_ascii=False, separators=(",", ":")
            )
            return _OpaqueAtom(key)
        parts: list[_NormNode] = []
        for out_name in node.use.outputs:
            comparison = node.comparisons.get(out_name)
            if comparison is None:
                return None
            single_use = replace(node.use, outputs=(out_name,))
            part = _normalize_single_comparison(FormulaOutputValue(single_use, out_name), comparison, signal_outputs)
            if part is None:
                return None
            parts.append(part)
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        return _combine_nodes(node.combine, parts, contradictions)
    if not node.items:
        return None
    children: list[_NormNode] = []
    for item in node.items:
        norm = _normalize_condition_node(item, contradictions, signal_outputs)
        if norm is None:
            return None
        children.append(norm)
    return _combine_nodes(node.combine, children, contradictions)


def _bound_json(value: float) -> float | str:
    if value == -inf:
        return "-inf"
    if value == inf:
        return "inf"
    return _norm_float(value)


def _norm_canonical_key(node: _NormNode) -> str:
    if isinstance(node, _IntervalAtom):
        ivs = [[_bound_json(iv.lo), iv.lo_inc, _bound_json(iv.hi), iv.hi_inc] for iv in node.intervals]
        return json.dumps(["interval", node.operand_key, ivs], ensure_ascii=False, separators=(",", ":"))
    if isinstance(node, _OpaqueAtom):
        return json.dumps(["opaque", node.canonical_key], ensure_ascii=False, separators=(",", ":"))
    child_keys = sorted({_norm_canonical_key(item) for item in node.items})
    return json.dumps([node.combine, child_keys], ensure_ascii=False, separators=(",", ":"))


def _is_unsatisfiable(node: _NormNode) -> bool:
    if isinstance(node, _IntervalAtom):
        return len(node.intervals) == 0
    if isinstance(node, _OpaqueAtom):
        return False
    if node.combine == "all":
        return any(_is_unsatisfiable(item) for item in node.items)
    return bool(node.items) and all(_is_unsatisfiable(item) for item in node.items)


def _implies(sub: _NormNode, sup: _NormNode) -> bool:
    if isinstance(sub, _GroupNode) and sub.combine == "any":
        return all(_implies(item, sup) for item in sub.items)
    if isinstance(sup, _GroupNode) and sup.combine == "all":
        return all(_implies(sub, item) for item in sup.items)
    if isinstance(sub, _GroupNode) and sub.combine == "all":
        if isinstance(sup, _GroupNode) and sup.combine == "any":
            return any(_implies(sub, item) for item in sup.items)
        return any(_implies(item, sup) for item in sub.items)
    if isinstance(sup, _GroupNode) and sup.combine == "any":
        return any(_implies(sub, item) for item in sup.items)
    if isinstance(sub, _IntervalAtom) and isinstance(sup, _IntervalAtom) and sub.operand_key == sup.operand_key:
        return _is_subset_intervals(sub.intervals, sup.intervals)
    return _norm_canonical_key(sub) == _norm_canonical_key(sup)


def diagnose_route_rules(
    node_id: str,
    config: RouteNode,
    *,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_SIGNAL_OUTPUTS,
) -> tuple[GraphWarning, ...]:
    """
    对单个条件分流节点的规则列表执行确定性静态诊断，仅返回非阻断警告：
    1. 简单区间矛盾（同一规范操作数在且组内区间交集为空，信号输出按离散值域 {0, 1} 投影）；
    2. 重复规则（与先前规则规范条件完全相同）；
    3. 仅互斥匹配检查同因子同参数确定遮蔽（先前规则在语义上确定包含后续规则）。
    不同参数、不同输入规范、不同输出以及因子间复杂比较均不做推测。

    :param node_id: 条件分流节点标识。
    :param config: 条件分流节点配置。
    :param signal_outputs: 公式标识到信号类命名输出集合的映射。
    :return: 按规则先后顺序排列的非阻断警告元组。
    """
    warnings: list[GraphWarning] = []
    analyzed: list[tuple[RouteRule, _NormNode, str]] = []
    for rule in config.rules:
        contradictions: list[str] = []
        norm = _normalize_condition_node(rule.condition, contradictions, signal_outputs)
        if norm is None:
            continue
        unsat = _is_unsatisfiable(norm)
        if unsat:
            warnings.append(
                GraphWarning(
                    kind="contradiction",
                    message=f"规则「{rule.name}」存在简单区间矛盾，该规则无法命中",
                    node_id=node_id,
                    port_id=rule.port_id,
                )
            )
        elif contradictions:
            warnings.append(
                GraphWarning(
                    kind="contradiction",
                    message=f"规则「{rule.name}」包含不可同时满足的简单区间条件",
                    node_id=node_id,
                    port_id=rule.port_id,
                )
            )
        key = _norm_canonical_key(norm)
        duplicate_of = next((prev_rule for prev_rule, _, prev_key in analyzed if prev_key == key), None)
        if duplicate_of is not None:
            warnings.append(
                GraphWarning(
                    kind="duplicate",
                    message=f"规则「{rule.name}」与先前规则「{duplicate_of.name}」条件重复"
                    + ("，将永远不会命中" if config.match_mode == "exclusive" else ""),
                    node_id=node_id,
                    port_id=rule.port_id,
                    related_port_id=duplicate_of.port_id,
                )
            )
        elif not unsat and config.match_mode == "exclusive":
            shadowed_by = next(
                (prev_rule for prev_rule, prev_norm, _ in analyzed if _implies(norm, prev_norm)),
                None,
            )
            if shadowed_by is not None:
                warnings.append(
                    GraphWarning(
                        kind="shadowed",
                        message=f"规则「{rule.name}」被先前规则「{shadowed_by.name}」确定遮蔽，将永远不会命中",
                        node_id=node_id,
                        port_id=rule.port_id,
                        related_port_id=shadowed_by.port_id,
                    )
                )
        analyzed.append((rule, norm, key))
    return tuple(warnings)


def diagnose_graph(
    graph: Graph,
    *,
    signal_outputs: Mapping[str, AbstractSet[str]] = _EMPTY_SIGNAL_OUTPUTS,
) -> tuple[GraphWarning, ...]:
    """
    收集整张工作流图中所有条件分流节点的非阻断规则诊断警告；不影响图校验与保存。

    :param graph: 工作流图配置。
    :param signal_outputs: 公式标识到信号类命名输出集合的映射。
    :return: 非阻断诊断警告元组。
    """
    result: list[GraphWarning] = []
    for node in graph.nodes:
        if isinstance(node.config, RouteNode):
            result.extend(diagnose_route_rules(node.node_id, node.config, signal_outputs=signal_outputs))
    return tuple(result)
