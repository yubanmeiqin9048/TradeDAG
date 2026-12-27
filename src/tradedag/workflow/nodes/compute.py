from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from tradedag_sdk.types import Problem, Subject

from tradedag.formula.models import FormulaSnapshot, SetStatSummary

from ..graph import dump
from ..models import ComputedField, ComputedValue, ComputeNode, Member
from .common import (
    BatchEvaluator,
    Evidence,
    NodeEvalEnv,
    OperandResult,
    RoundCache,
    apply_missing_fallback,
    evaluate_operand,
    resolve_dynamic_params,
)


@dataclass(frozen=True)
class ComputeCalculation:
    """
    计算节点单次求值的成员结果与集合统计汇总。
    """

    members: tuple[Member, ...]
    set_stats: tuple[SetStatSummary, ...] = ()


def calculate_compute_detailed(
    env: NodeEvalEnv,
    node_id: str,
    node_name: str,
    config: ComputeNode,
    rows: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> ComputeCalculation:
    """
    顺序求值计算节点的命名字段与多输出公式，固定计算时点与结果到成员上，并返回集合统计汇总。
    """
    evaluator = BatchEvaluator(env, node_id, rows, cache, evidence, ttl, check)
    computed_at = env.clock.now()
    display_name = node_name.strip() or f"计算 {node_id[:6]}"
    active = [m for m in rows if m.subject not in evaluator.skipped]
    current_member = {m.subject: m for m in active}
    local_computed: dict[Subject, dict[str, ComputedValue]] = {m.subject: {} for m in active}

    for item in config.fields:
        if isinstance(item, ComputedField):
            field_name = item.name.strip()
            evaluated = evaluate_operand(
                item.value,
                [current_member[m.subject] for m in active],
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed=local_computed,
                stat_label=field_name,
            )
            for m in active:
                res = evaluated[m.subject]
                current_member[m.subject] = res.member
                local_computed[m.subject][field_name] = ComputedValue(
                    source_node_id=node_id,
                    source_node_name=display_name,
                    name=field_name,
                    value=res.value if res.problem is None else None,
                    unit=item.unit,
                    computed_at=computed_at,
                    problem=res.problem,
                    stat_summary=res.stat_summary,
                )
        else:
            snap = snapshots[dump(item.use)]
            param_values, updated_members = resolve_dynamic_params(
                item.use,
                [current_member[m.subject] for m in active],
                evaluator,
                snapshots,
                rank_data_backed=rank_data_backed,
                local_computed=local_computed,
            )
            has_dyn = any(bool(pv) for pv in param_values.values())
            multi = evaluator.evaluate_formula_multi(
                [updated_members[m.subject] for m in active],
                snap,
                security_override=item.use.security,
                parameter_values=param_values if has_dyn else None,
            )
            for out_name in item.use.outputs:
                field_name = item.aliases.get(out_name, out_name).strip()
                per_out: dict[Subject, OperandResult] = {}
                for m in active:
                    updated, values_map, prob = multi[m.subject]
                    current_member[m.subject] = updated
                    if prob is not None or values_map is None or out_name not in values_map:
                        per_out[m.subject] = OperandResult(
                            updated,
                            problem=prob
                            or Problem(
                                "missing_input",
                                f"公式输出「{out_name}」缺失",
                                node_id=node_id,
                                subject=m.subject,
                                output=out_name,
                            ),
                        )
                    else:
                        per_out[m.subject] = OperandResult(updated, value=values_map[out_name], data_backed=True)
                per_out = apply_missing_fallback(
                    item.fallback,
                    per_out,
                    active,
                    evaluator,
                    snapshots,
                    rank_data_backed=rank_data_backed,
                    local_computed=local_computed,
                )
                for m in active:
                    res = per_out[m.subject]
                    current_member[m.subject] = res.member
                    local_computed[m.subject][field_name] = ComputedValue(
                        source_node_id=node_id,
                        source_node_name=display_name,
                        name=field_name,
                        value=res.value if res.problem is None else None,
                        unit="number",
                        computed_at=computed_at,
                        problem=res.problem,
                    )

    evaluator.finalize_evidence(m.subject for m in active)
    result: list[Member] = []
    for m in rows:
        if m.subject in evaluator.skipped:
            result.append(evaluator.skipped[m.subject])
            continue
        cur = current_member[m.subject]
        merged: dict[tuple[str, str], ComputedValue] = {(cv.source_node_id, cv.name): cv for cv in cur.computed_fields}
        for cv in local_computed[m.subject].values():
            merged[(cv.source_node_id, cv.name)] = cv
        ordered_fields = tuple(merged[key] for key in sorted(merged))
        result.append(replace(cur, computed_fields=ordered_fields))
    return ComputeCalculation(tuple(result), evaluator.set_stat_summaries())


def calculate_compute(
    env: NodeEvalEnv,
    node_id: str,
    node_name: str,
    config: ComputeNode,
    rows: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> tuple[Member, ...]:
    """
    顺序求值计算节点的命名字段与多输出公式，固定计算时点与结果到成员上；单股字段缺失保留原因，公共失败阻断节点。
    """
    return calculate_compute_detailed(
        env,
        node_id,
        node_name,
        config,
        rows,
        snapshots,
        cache,
        evidence,
        ttl,
        check,
        rank_data_backed=rank_data_backed,
    ).members


__all__ = ["ComputeCalculation", "calculate_compute", "calculate_compute_detailed"]
