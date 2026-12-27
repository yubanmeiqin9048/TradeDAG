from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from tradedag_sdk.types import PositionKey, Problem, Subject

from tradedag.formula.models import Dependencies, Formulas, FormulaSnapshot, SetStatSummary

from ..collections import not_evaluated_tree
from ..condition_history import RawRouteDecision, RouteGatingInput
from ..graph import dump, uses
from ..models import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    Member,
    RouteNode,
    RuleEvaluation,
    iter_conditions,
)
from .common import (
    BatchEvaluator,
    Evidence,
    NodeEvalEnv,
    RoundCache,
    collapse_by_security,
    eval_condition_node,
    value_spec_uses_position,
)


@dataclass(frozen=True)
class RouteCalculation:
    """
    条件分流单次计算的按出口归属结果与成员级不可计算清单。

    by_port 和 skipped_by_port 分别保存普通及兜底出口的确定成员和归属未知成员。
    incomputable 是本节点新产生的不可计算出口成员，upstream_skipped 只随带上游未知成员。
    skipped 按输入顺序汇总两类不可计算成员，每个成员只计一次，允许同时命中普通出口。
    """

    by_port: dict[str, tuple[Member, ...]]
    skipped: tuple[Member, ...]
    incomputable: tuple[Member, ...]
    upstream_skipped: tuple[Member, ...]
    skipped_by_port: dict[str, tuple[Member, ...]]
    gating: RouteGatingInput | None = None
    set_stats: tuple[SetStatSummary, ...] = ()


@dataclass
class _RouteDecision:
    member: Member
    evaluations: list[RuleEvaluation] = field(default_factory=list)
    matched_data_backed: dict[str, bool] = field(default_factory=dict)
    unknowns: dict[str, Problem] = field(default_factory=dict)
    fallback_data_backed: bool = False
    matched_evidence: Evidence | None = None
    fallback_evidence: Evidence | None = None


def _merge_route_evidence(current: Evidence | None, proof: Evidence) -> Evidence:
    if current is None:
        return proof
    current.merge(proof)
    return current


def route_uses_position_fields(formulas: Formulas, config: RouteNode, snapshots: Mapping[str, FormulaSnapshot]) -> bool:
    """
    判断条件分流节点是否引用了依赖当前单元口径的持仓、单元、交易事实或在途委托字段。
    """
    for rule in config.rules:
        for cond in iter_conditions(rule.condition):
            if value_spec_uses_position(cond.left) or value_spec_uses_position(cond.comparison.threshold):
                return True
            if cond.comparison.upper is not None and value_spec_uses_position(cond.comparison.upper):
                return True
    for use in uses(config):
        snap = snapshots.get(dump(use))
        if snap is None:
            continue
        dep = formulas.dependencies(snap.definition, snap.use)
        if isinstance(dep, Dependencies) and dep.position_fields:
            return True
    return False


def calculate_route(
    env: NodeEvalEnv,
    node_id: str,
    config: RouteNode,
    rows: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> RouteCalculation:
    """
    按所选匹配模式对每个成员执行嵌套条件组的 Kleene 三值判断与短路求值：
    互斥匹配在命中或不可计算时停止，独立匹配保留每路的归属、不可计算原因和替代判断资格。
    全部规则明确为否才进入「其他」。仅独立非纯常量条件得出明确结果时才解除受限成员的交易资格限制；
    缓存由单轮独占，公共失败立即抛出。
    """
    uses_current_pos = route_uses_position_fields(env.formulas, config, snapshots)
    per_unit = bool(config.unit_ids) or (
        uses_current_pos
        and any(
            m.problem is None
            and (
                len(m.unit_ids) > 1
                or len(m.holdings) > 1
                or (len(m.unit_ids) == 1 and not isinstance(m.subject, PositionKey))
            )
            for m in rows
        )
    )
    eval_rows: tuple[Member, ...]
    if per_unit:
        expanded: list[Member] = []
        for m in rows:
            if m.problem is not None:
                expanded.append(m)
                continue
            if config.unit_ids:
                target_units = config.unit_ids
            else:
                target_units = (
                    m.unit_ids
                    or tuple(h.unit_id for h in m.holdings)
                    or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
                )
            if target_units:
                by_uid = {h.unit_id: h for h in m.holdings}
                for uid in target_units:
                    holding = by_uid.get(uid)
                    uid_orders = tuple(o for o in m.open_orders if o.unit_id == uid)
                    expanded.append(
                        replace(
                            m,
                            subject=PositionKey(uid, m.security),
                            unit_ids=(uid,),
                            holdings=(holding,) if holding is not None else (),
                            open_orders=uid_orders,
                            shares=holding.shares if holding is not None else None,
                        )
                    )
            else:
                expanded.append(m)
        eval_rows = tuple(expanded)
    else:
        eval_rows = rows

    evaluator = BatchEvaluator(
        env, node_id, eval_rows, cache, evidence, ttl, check, raw_input_rows=rows, per_unit=per_unit
    )
    upstream_skipped = dict(evaluator.skipped)
    undecided = [m for m in eval_rows if m.subject not in upstream_skipped]
    decisions = {member.subject: _RouteDecision(member) for member in undecided}
    independent = config.match_mode == "independent"
    evaluation_order = {rule.port_id: index for index, rule in enumerate(config.rules)}
    rules = sorted(config.rules, key=lambda rule: rule.port_id) if independent else config.rules

    for rule in rules:
        if independent:
            evaluator.member_evidence = {
                member.subject: Evidence(evidence.deadline, deadline_reason=evidence.deadline_reason)
                for member in undecided
            }
        if not independent:
            for decision in decisions.values():
                if decision.matched_data_backed or decision.unknowns:
                    decision.evaluations.append(
                        RuleEvaluation(rule.port_id, "not_evaluated", not_evaluated_tree(rule.condition))
                    )
        if not undecided:
            continue
        outcomes = eval_condition_node(
            rule.condition, undecided, evaluator, snapshots, rank_data_backed=rank_data_backed
        )
        next_undecided: list[Member] = []
        for m in undecided:
            sub = m.subject
            out = outcomes[sub]
            decision = decisions[sub]
            decision.member = out.member
            decision.evaluations.append(RuleEvaluation(rule.port_id, out.evaluation.status, out.evaluation))
            if out.evaluation.status == "matched":
                decision.matched_data_backed[rule.port_id] = out.data_backed
            elif out.evaluation.status == "not_computable":
                decision.unknowns[rule.port_id] = out.evaluation.problem or Problem(
                    "missing_input", "条件不可计算", node_id=node_id, subject=sub
                )
            elif out.data_backed:
                decision.fallback_data_backed = True
            if independent and out.evaluation.status in ("matched", "not_matched"):
                proof = evaluator.member_evidence[sub]
                if out.evaluation.status == "matched":
                    decision.matched_evidence = _merge_route_evidence(decision.matched_evidence, proof)
                else:
                    decision.fallback_evidence = _merge_route_evidence(decision.fallback_evidence, proof)
            if independent or out.evaluation.status == "not_matched":
                next_undecided.append(out.member)
        undecided = next_undecided

    raw_decisions: dict[Subject, RawRouteDecision] = {}
    routed: dict[str, list[Member]] = {rule.port_id: [] for rule in config.rules}
    routed[ROUTE_OTHER_PORT_ID] = []
    skipped_list: list[Member] = []
    incomputable_list: list[Member] = []
    skipped_by_port: dict[str, list[Member]] = {port_id: [] if independent else skipped_list for port_id in routed}
    for m in eval_rows:
        sub = m.subject
        if sub in upstream_skipped:
            skipped_list.append(upstream_skipped[sub])
            if independent:
                for skipped in skipped_by_port.values():
                    skipped.append(m)
            continue
        decision = decisions[sub]
        if independent:
            decision.evaluations.sort(key=lambda evaluation: evaluation_order[evaluation.port_id])
        resolved = evaluator.resolved_member(decision.member)
        raw_decisions[sub] = RawRouteDecision(
            member=resolved,
            evaluations=tuple(decision.evaluations),
            matched_data_backed=dict(decision.matched_data_backed),
            unknowns=dict(decision.unknowns),
            fallback_data_backed=decision.fallback_data_backed,
        )
        cur = replace(resolved, evaluations=tuple(decision.evaluations))
        if decision.unknowns:
            final_m = replace(
                cur,
                problem=next(iter(decision.unknowns.values())),
                matched_port_id=ROUTE_INCOMPUTABLE_PORT_ID,
                stop_reason=None if independent else "incomputable",
            )
            skipped_list.append(final_m)
            incomputable_list.append(final_m)
            if independent:
                for port_id, problem in decision.unknowns.items():
                    skipped_by_port[port_id].append(replace(final_m, problem=problem))
                if not decision.matched_data_backed:
                    skipped_by_port[ROUTE_OTHER_PORT_ID].append(final_m)
        elif not decision.matched_data_backed:
            decision.matched_data_backed[ROUTE_OTHER_PORT_ID] = decision.fallback_data_backed
        for port_id, data_backed in decision.matched_data_backed.items():
            routed[port_id].append(
                replace(
                    cur,
                    trade_restricted=cur.trade_restricted and not data_backed,
                    matched_port_id=port_id,
                    stop_reason=None
                    if independent
                    else "fallback_other"
                    if port_id == ROUTE_OTHER_PORT_ID
                    else "matched_rule",
                )
            )

    if independent:
        evaluator.member_evidence = {
            sub: proof
            for sub, decision in decisions.items()
            if decision.matched_data_backed
            and (proof := decision.matched_evidence or decision.fallback_evidence) is not None
        }
    evaluator.finalize_evidence(sub for sub, decision in decisions.items() if decision.matched_data_backed)
    gating_input = RouteGatingInput(
        eval_rows=eval_rows,
        decisions=raw_decisions,
        upstream_skipped=upstream_skipped,
        per_unit=per_unit,
    )
    if per_unit:
        return RouteCalculation(
            by_port={port_id: collapse_by_security(members) for port_id, members in routed.items()},
            skipped=collapse_by_security(skipped_list),
            incomputable=collapse_by_security(incomputable_list),
            upstream_skipped=collapse_by_security(upstream_skipped.values()),
            skipped_by_port={port_id: collapse_by_security(items) for port_id, items in skipped_by_port.items()},
            gating=gating_input,
            set_stats=evaluator.set_stat_summaries(),
        )
    return RouteCalculation(
        by_port={port_id: tuple(members) for port_id, members in routed.items()},
        skipped=tuple(skipped_list),
        incomputable=tuple(incomputable_list),
        upstream_skipped=tuple(upstream_skipped.values()),
        skipped_by_port={port_id: tuple(items) for port_id, items in skipped_by_port.items()},
        gating=gating_input,
        set_stats=evaluator.set_stat_summaries(),
    )


__all__ = ["RouteCalculation", "calculate_route", "route_uses_position_fields"]
