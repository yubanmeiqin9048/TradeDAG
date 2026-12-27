from __future__ import annotations

from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace

from tradedag_sdk.types import Problem, Security, Subject

from tradedag.formula.models import FormulaSnapshot, SetStatSummary

from ..collections import combine, rank
from ..models import Member, SetNode, SortNode, TakeNode
from .common import BatchEvaluator, Evidence, NodeEvalEnv, RoundCache, evaluate_operand


@dataclass(frozen=True)
class SortCalculation:
    """
    排序节点单次求值的有序成员、集合统计汇总及全员不可计算阻断标识。
    """

    members: tuple[Member, ...]
    all_incomputable: bool = False
    set_stats: tuple[SetStatSummary, ...] = ()


def calculate_sort(
    env: NodeEvalEnv,
    node_id: str,
    config: SortNode,
    rows: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> SortCalculation:
    """
    为排序节点固定输入、完成整批排序并应用可选内联前 N 截取；未知成员不占前 N 名额，非空全不可计算标记阻断。
    """
    active_terms = [t for t in config.terms if t.weight]
    evaluator = BatchEvaluator(env, node_id, rows, cache, evidence, ttl, check)
    undecided = [m for m in rows if m.subject not in evaluator.skipped]
    current_member = {m.subject: m for m in undecided}
    term_values: dict[Subject, list[float]] = {m.subject: [] for m in undecided}
    for term in active_terms:
        live = [current_member[m.subject] for m in undecided if m.subject not in evaluator.skipped]
        evaluated = evaluate_operand(term.value, live, evaluator, snapshots, rank_data_backed=rank_data_backed)
        for m in live:
            res = evaluated[m.subject]
            current_member[m.subject] = res.member
            if res.problem is not None or res.value is None:
                evaluator.skipped[m.subject] = replace(
                    res.member,
                    problem=res.problem or Problem("missing_input", "排序依据缺失", node_id=node_id, subject=m.subject),
                )
            else:
                term_values[m.subject].append(res.value)
    valid = [current_member[m.subject] for m in undecided if m.subject not in evaluator.skipped]
    evaluator.finalize_evidence(m.subject for m in valid)
    computed = rank(node_id, config, tuple(valid), term_values=term_values)
    if config.top_n is not None:
        computed = computed[: config.top_n]
    skipped_rows = tuple(evaluator.skipped[m.subject] for m in rows if m.subject in evaluator.skipped)
    return SortCalculation(
        members=computed + skipped_rows,
        all_incomputable=bool(rows) and not valid and bool(skipped_rows),
        set_stats=evaluator.set_stat_summaries(),
    )


def evaluate_take(config: TakeNode, members: tuple[Member, ...]) -> tuple[Member, ...]:
    """
    按当前顺序截取前 count 个有效成员，保留不可计算成员供下游三态集合运算使用。
    """
    valid = tuple(m for m in members if m.problem is None)
    return valid[: config.count] + tuple(m for m in members if m.problem is not None)


def evaluate_set(
    config: SetNode,
    inputs: tuple[tuple[str, tuple[Member, ...]], ...],
    *,
    source_snapshots: Mapping[str, AbstractSet[Security]],
    required_sources: AbstractSet[str],
) -> tuple[Member, ...]:
    """
    对多路输入集合执行三态并集、交集或差集合并，并统计去重后的外部策略命中数。
    """
    return combine(
        config,
        inputs,
        source_snapshots=source_snapshots,
        required_sources=required_sources,
    )


__all__ = ["SortCalculation", "calculate_sort", "evaluate_set", "evaluate_take"]
