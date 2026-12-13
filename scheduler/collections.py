"""
同轮集合、筛选与排序；这些操作不读取外部服务，也不改变原输入成员。
"""

from collections.abc import Sequence
from dataclasses import replace
from math import fsum
from typing import Literal

from contracts.common import PositionKey, Problem, Subject
from contracts.formulas import FormulaSnapshot
from contracts.workflows import (
    CompareCondition,
    Comparison,
    ComparisonMeasurement,
    ConditionEvaluation,
    ConditionGroup,
    ConditionNode,
    ConditionStatus,
    ConstantOperand,
    FormulaCondition,
    FormulaOperand,
    Member,
    NumericOperand,
    RouteRule,
    RuleEvaluation,
    ScalarOperand,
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
                evaluations=(),
                matched_port_id=None,
                stop_reason=None,
                score=None,
                rank=None,
                sort_node_id=None,
                name=next((m.name for m in merged if m.name), chosen.name),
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
    return ConditionEvaluation(kind="compare", status="not_evaluated")


def _resolve_precomputed_operand(
    op: NumericOperand,
    member: Member,
    snapshots: dict[str, FormulaSnapshot],
) -> tuple[float | None, Problem | None]:
    if isinstance(op, ConstantOperand):
        return float(op.value), None
    if isinstance(op, ScalarOperand):
        val = member.rank if op.value == "rank" else member.score
        if val is None:
            return None, Problem("missing_input", "缺少排序依据", subject=member.subject)
        return float(val), None
    assert isinstance(op, FormulaOperand)
    snap = snapshots.get(dump(op.use))
    if snap is None:
        return None, Problem(
            "missing_input", "缺少公式快照", subject=member.subject, formula_id=op.use.formula_id, output=op.output
        )
    values = member.outputs.get(snap.snapshot_id, {})
    if op.output not in values:
        return None, Problem(
            "missing_input", "缺少公式输出值", subject=member.subject, formula_id=op.use.formula_id, output=op.output
        )
    return float(values[op.output]), None


def _eval_precomputed_comparison(
    left_val: float | None,
    left_problem: Problem | None,
    comparison: Comparison,
    member: Member,
    snapshots: dict[str, FormulaSnapshot],
) -> tuple[ConditionStatus, Problem | None, ComparisonMeasurement]:
    right_val = float(comparison.threshold.value) if isinstance(comparison.threshold, ConstantOperand) else None
    upper_val = (
        float(comparison.upper.value)
        if comparison.operator == "between" and isinstance(comparison.upper, ConstantOperand)
        else None
    )
    if left_problem is not None or left_val is None:
        return (
            "not_computable",
            left_problem or Problem("missing_input", "缺少左侧比较值", subject=member.subject),
            ComparisonMeasurement(left_value=None, right_value=right_val, upper_value=upper_val),
        )
    r_val, r_prob = _resolve_precomputed_operand(comparison.threshold, member, snapshots)
    if r_prob is not None or r_val is None:
        return (
            "not_computable",
            r_prob or Problem("missing_input", "缺少右侧比较值", subject=member.subject),
            ComparisonMeasurement(left_value=left_val, right_value=None, upper_value=upper_val),
        )
    u_val: float | None = None
    if comparison.operator == "between":
        if comparison.upper is None:
            return (
                "not_computable",
                Problem("invalid", "闭区间缺少上限", subject=member.subject),
                ComparisonMeasurement(left_value=left_val, right_value=r_val, upper_value=None),
            )
        u_val, u_prob = _resolve_precomputed_operand(comparison.upper, member, snapshots)
        if u_prob is not None or u_val is None:
            return (
                "not_computable",
                u_prob or Problem("missing_input", "缺少闭区间上限值", subject=member.subject),
                ComparisonMeasurement(left_value=left_val, right_value=r_val, upper_value=None),
            )
    matched = compare_value(comparison.operator, left_val, r_val, u_val)
    return (
        "matched" if matched else "not_matched",
        None,
        ComparisonMeasurement(left_value=left_val, right_value=r_val, upper_value=u_val),
    )


def _eval_precomputed_node(
    node: ConditionNode,
    member: Member,
    snapshots: dict[str, FormulaSnapshot],
    matched: dict[tuple[Subject, str], bool],
) -> ConditionEvaluation:
    if isinstance(node, ConditionGroup):
        child_evals: list[ConditionEvaluation] = []
        unknown_problem: Problem | None = None
        decided: ConditionStatus | None = None
        for item in node.items:
            if decided is not None:
                child_evals.append(not_evaluated_tree(item))
                continue
            child = _eval_precomputed_node(item, member, snapshots, matched)
            child_evals.append(child)
            if child.status == "not_computable":
                unknown_problem = unknown_problem or child.problem
            elif node.combine == "all" and child.status == "not_matched":
                decided = "not_matched"
            elif node.combine == "any" and child.status == "matched":
                decided = "matched"
        if decided is not None:
            status = decided
            problem = None
        elif unknown_problem is not None:
            status = "not_computable"
            problem = unknown_problem
        else:
            status = "matched" if node.combine == "all" else "not_matched"
            problem = None
        return ConditionEvaluation(
            kind="group",
            status=status,
            combine=node.combine,
            items=tuple(child_evals),
            problem=problem,
        )
    if isinstance(node, FormulaCondition):
        snapshot_id = snapshots[dump(node.use)].snapshot_id
        if not node.use.outputs:
            flag = matched.get((member.subject, snapshot_id))
            if flag is None:
                return ConditionEvaluation(
                    kind="formula",
                    status="not_computable",
                    combine=node.combine,
                    problem=Problem("missing_input", "缺少公式判断结果", subject=member.subject),
                )
            return ConditionEvaluation(
                kind="formula",
                status="matched" if flag else "not_matched",
                combine=node.combine,
            )
        values = member.outputs.get(snapshot_id, {})
        out_statuses: dict[str, ConditionStatus] = {}
        out_measurements: dict[str, ComparisonMeasurement] = {}
        unknown_problem = None
        decided = None
        for name in node.use.outputs:
            if decided is not None:
                out_statuses[name] = "not_evaluated"
                continue
            if name not in values:
                left_val = None
                left_prob = Problem(
                    "missing_input",
                    "缺少公式输出值",
                    subject=member.subject,
                    formula_id=node.use.formula_id,
                    output=name,
                )
            else:
                left_val = float(values[name])
                left_prob = None
            out_status, out_prob, measurement = _eval_precomputed_comparison(
                left_val, left_prob, node.comparisons[name], member, snapshots
            )
            out_statuses[name] = out_status
            out_measurements[name] = measurement
            if out_status == "not_computable":
                unknown_problem = unknown_problem or out_prob
                continue
            if node.combine == "all" and out_status == "not_matched":
                decided = "not_matched"
            elif node.combine == "any" and out_status == "matched":
                decided = "matched"
        if decided is not None:
            status = decided
            problem = None
        elif unknown_problem is not None:
            status = "not_computable"
            problem = unknown_problem
        else:
            status = "matched" if node.combine == "all" else "not_matched"
            problem = None
        return ConditionEvaluation(
            kind="formula",
            status=status,
            combine=node.combine,
            outputs=out_statuses,
            problem=problem,
            output_measurements=out_measurements,
        )
    assert isinstance(node, CompareCondition)
    left_val, left_prob = _resolve_precomputed_operand(node.left, member, snapshots)
    status, problem, measurement = _eval_precomputed_comparison(left_val, left_prob, node.comparison, member, snapshots)
    return ConditionEvaluation(
        kind="compare",
        status=status,
        problem=problem,
        measurement=measurement,
    )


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
    对已完成输入求值的成员按 Kleene 三值逻辑与短路顺序评估单条规则，按原顺序拆分为明确满足与明确不满足两组。
    当传入 `real_flags`（与 `rule.condition.items` 一一对应的非纯常量标记）时，仅在独立真实条件实际决定命中或否决时
    才允许解除受限成员的交易资格限制。

    :param rule: 当前评估的条件分流规则。
    :param rows: 尚未命中前序规则且已完成前置求值的有效成员元组。
    :param snapshots: 本轮公式引用规范键到公式快照的映射。
    :param matched: 仅筛选公式的 `(subject, snapshot_id) -> bool` 匹配结果映射。
    :param real_flags: 与 `rule.condition.items` 一一对应的非纯常量标记；省略时默认均视为有效条件。
    :param lifted_other: 可选输出集合，记录本规则由真实条件明确否决从而允许在兜底「其他」解除受限的成员主体。
    :return: `(明确满足本规则的成员元组, 明确不满足本规则的成员元组)`。
    """
    flags = tuple(real_flags) if real_flags is not None else tuple(True for _ in rule.condition.items)
    passed: list[Member] = []
    unmatched: list[Member] = []
    for m in rows:
        cond_eval = _eval_precomputed_node(rule.condition, m, snapshots, matched)
        rule_eval = RuleEvaluation(rule.port_id, cond_eval.status, cond_eval)
        if cond_eval.status == "matched":
            lifted = any(flag and child.status == "matched" for flag, child in zip(flags, cond_eval.items, strict=True))
            restricted = m.trade_restricted and not lifted
            passed.append(
                replace(
                    m,
                    evaluations=(*m.evaluations, rule_eval),
                    trade_restricted=restricted,
                    matched_port_id=rule.port_id,
                    stop_reason="matched_rule",
                )
            )
        elif cond_eval.status == "not_matched":
            if lifted_other is not None and any(
                flag and child.status == "not_matched" for flag, child in zip(flags, cond_eval.items, strict=True)
            ):
                lifted_other.add(m.subject)
            unmatched.append(replace(m, evaluations=(*m.evaluations, rule_eval)))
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
