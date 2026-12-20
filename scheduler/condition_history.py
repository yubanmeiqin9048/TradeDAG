"""
条件分流规则的规范指纹计算与确认/放行状态机；全部为无 I/O 纯逻辑，供节点原子发布事务内执行。
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Literal

from pydantic_core import to_jsonable_python

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security, Subject
from contracts.data import InputSpec
from contracts.formulas import (
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    SetStatValue,
    ValueSpec,
)
from contracts.workflows import (
    ROUTE_INCOMPUTABLE_PORT_ID,
    ROUTE_OTHER_PORT_ID,
    CompareCondition,
    ComputedField,
    ComputedFormulaOutputs,
    ComputeFieldSpec,
    ComputeNode,
    Condition,
    ConditionHistoryRecord,
    FormulaCondition,
    Member,
    RouteNode,
    RouteRule,
    RuleEvaluation,
    iter_conditions,
)
from factors.validation import compile_expression
from scheduler.fields import BUILTIN_EXPRESSION_FIELD_MAP
from scheduler.store import dump

if TYPE_CHECKING:
    from scheduler.graph import Step

_LUNCH_START = time(11, 30)
_LUNCH_END = time(13, 0)
_DEFAULT_EXPRESSION_INPUT_SPEC = InputSpec("day", "none", False, 120)


def rule_is_stateful(rule: RouteRule) -> bool:
    """
    判断单条规则是否启用了非默认的确认要求或放行门控（需要持久化正式条件历史）。

    :param rule: 待判断的条件分流规则。
    :return: 需要条件历史门控时返回 True。
    """
    return rule.confirmation.mode != "immediate" or rule.pass_mode != "every_match"


def has_stateful_rules(config: RouteNode) -> bool:
    """
    判断条件分流节点是否包含任意需要正式条件历史门控的规则。

    :param config: 条件分流节点配置。
    :return: 至少存在一条有状态规则时返回 True。
    """
    return any(rule_is_stateful(rule) for rule in config.rules)


def _iter_value_spec_formula_uses(spec: ValueSpec) -> Iterator[FormulaUse]:
    if isinstance(spec, FormulaOutputValue):
        yield spec.use
        for param in spec.use.parameters.values():
            if not isinstance(param, (int, float)):
                yield from _iter_value_spec_formula_uses(param)
        if spec.fallback is not None and not isinstance(spec.fallback, (int, float)):
            yield from _iter_value_spec_formula_uses(spec.fallback)
    elif isinstance(spec, SetStatValue):
        if spec.target is not None:
            yield from _iter_value_spec_formula_uses(spec.target)
        if spec.condition is not None:
            for cond in iter_conditions(spec.condition):
                yield from _iter_condition_formula_uses(cond)
        if spec.fallback is not None and not isinstance(spec.fallback, (int, float)):
            yield from _iter_value_spec_formula_uses(spec.fallback)
    elif (
        isinstance(spec, (FieldRefValue, ExpressionValue))
        and spec.fallback is not None
        and not isinstance(spec.fallback, (int, float))
    ):
        yield from _iter_value_spec_formula_uses(spec.fallback)


def _iter_condition_formula_uses(cond: Condition) -> Iterator[FormulaUse]:
    if isinstance(cond, FormulaCondition):
        yield cond.use
        for param in cond.use.parameters.values():
            if not isinstance(param, (int, float)):
                yield from _iter_value_spec_formula_uses(param)
        for comp in cond.comparisons.values():
            yield from _iter_value_spec_formula_uses(comp.threshold)
            if comp.upper is not None:
                yield from _iter_value_spec_formula_uses(comp.upper)
        return
    if isinstance(cond, CompareCondition):
        yield from _iter_value_spec_formula_uses(cond.left)
        yield from _iter_value_spec_formula_uses(cond.comparison.threshold)
        if cond.comparison.upper is not None:
            yield from _iter_value_spec_formula_uses(cond.comparison.upper)


def _iter_value_spec_computed_refs(
    spec: ValueSpec, known_computed_names: AbstractSet[str]
) -> Iterator[tuple[str | None, str]]:
    if isinstance(spec, FieldRefValue):
        if spec.namespace == "computed":
            yield (spec.source_node_id, spec.field)
        if spec.fallback is not None and not isinstance(spec.fallback, (int, float)):
            yield from _iter_value_spec_computed_refs(spec.fallback, known_computed_names)
    elif isinstance(spec, ExpressionValue):
        if known_computed_names:
            ext = set(known_computed_names) | set(BUILTIN_EXPRESSION_FIELD_MAP)
            try:
                sel = compile_expression(
                    spec.text,
                    spec.input_spec or _DEFAULT_EXPRESSION_INPUT_SPEC,
                    external_variables=ext,
                )
            except Rejected:
                sel = None
            if sel is not None:
                for var in sel.deps.variable_fields:
                    if var in known_computed_names:
                        yield (None, var)
        if spec.fallback is not None and not isinstance(spec.fallback, (int, float)):
            yield from _iter_value_spec_computed_refs(spec.fallback, known_computed_names)
    elif isinstance(spec, FormulaOutputValue):
        for param in spec.use.parameters.values():
            if not isinstance(param, (int, float)):
                yield from _iter_value_spec_computed_refs(param, known_computed_names)
        if spec.fallback is not None and not isinstance(spec.fallback, (int, float)):
            yield from _iter_value_spec_computed_refs(spec.fallback, known_computed_names)
    elif isinstance(spec, SetStatValue):
        if spec.target is not None:
            yield from _iter_value_spec_computed_refs(spec.target, known_computed_names)
        if spec.condition is not None:
            for cond in iter_conditions(spec.condition):
                yield from _iter_condition_computed_refs(cond, known_computed_names)
        if spec.fallback is not None and not isinstance(spec.fallback, (int, float)):
            yield from _iter_value_spec_computed_refs(spec.fallback, known_computed_names)


def _iter_condition_computed_refs(
    cond: Condition, known_computed_names: AbstractSet[str]
) -> Iterator[tuple[str | None, str]]:
    if isinstance(cond, FormulaCondition):
        for param in cond.use.parameters.values():
            if not isinstance(param, (int, float)):
                yield from _iter_value_spec_computed_refs(param, known_computed_names)
        for comp in cond.comparisons.values():
            yield from _iter_value_spec_computed_refs(comp.threshold, known_computed_names)
            if comp.upper is not None:
                yield from _iter_value_spec_computed_refs(comp.upper, known_computed_names)
        return
    if isinstance(cond, CompareCondition):
        yield from _iter_value_spec_computed_refs(cond.left, known_computed_names)
        yield from _iter_value_spec_computed_refs(cond.comparison.threshold, known_computed_names)
        if cond.comparison.upper is not None:
            yield from _iter_value_spec_computed_refs(cond.comparison.upper, known_computed_names)


def _rule_formula_uses(rule: RouteRule) -> tuple[str, ...]:
    keys = [dump(use) for cond in iter_conditions(rule.condition) for use in _iter_condition_formula_uses(cond)]
    return tuple(dict.fromkeys(keys))


def _upstream_compute_nodes(steps: Sequence[Step], node_id: str | None) -> dict[str, ComputeNode]:
    if not steps:
        return {}
    by_id = {step.node.node_id: step for step in steps}
    if node_id is None or node_id not in by_id:
        return {step.node.node_id: step.node.config for step in steps if isinstance(step.node.config, ComputeNode)}
    ancestors: dict[str, ComputeNode] = {}
    queue: deque[str] = deque(by_id[node_id].parents)
    visited: set[str] = set()
    while queue:
        cur_id = queue.popleft()
        if cur_id in visited:
            continue
        visited.add(cur_id)
        step = by_id.get(cur_id)
        if step is None:
            continue
        if isinstance(step.node.config, ComputeNode):
            ancestors[cur_id] = step.node.config
        queue.extend(step.parents)
    return ancestors


def _collect_upstream_compute_basis(
    rule: RouteRule,
    steps: Sequence[Step],
    node_id: str | None,
) -> tuple[dict[str, object], tuple[str, ...]]:
    upstream_computes = _upstream_compute_nodes(steps, node_id)
    if not upstream_computes:
        return {}, ()
    defs_by_key: dict[tuple[str, str], ComputeFieldSpec] = {}
    nodes_by_field: dict[str, list[str]] = {}
    for cid in sorted(upstream_computes):
        for item in upstream_computes[cid].fields:
            if isinstance(item, ComputedField):
                defs_by_key[(cid, item.name)] = item
                nodes_by_field.setdefault(item.name, []).append(cid)
            elif isinstance(item, ComputedFormulaOutputs):
                for out_name in item.use.outputs:
                    exported = item.aliases.get(out_name, out_name)
                    defs_by_key[(cid, exported)] = item
                    nodes_by_field.setdefault(exported, []).append(cid)
    known_names = set(nodes_by_field)
    pending: deque[tuple[str | None, str]] = deque(
        ref for cond in iter_conditions(rule.condition) for ref in _iter_condition_computed_refs(cond, known_names)
    )
    visited: set[tuple[str, str]] = set()
    compute_defs: dict[str, object] = {}
    extra_use_keys: list[str] = []
    while pending:
        src_nid, fname = pending.popleft()
        targets = (
            [(src_nid, fname)]
            if src_nid is not None and (src_nid, fname) in defs_by_key
            else [(cid, fname) for cid in nodes_by_field.get(fname, ())]
        )
        for key in targets:
            if key in visited:
                continue
            visited.add(key)
            cid, resolved_name = key
            item = defs_by_key[key]
            compute_defs[f"{cid}:{resolved_name}"] = to_jsonable_python(item)
            if isinstance(item, ComputedField):
                extra_use_keys.extend(dump(u) for u in _iter_value_spec_formula_uses(item.value))
                pending.extend(_iter_value_spec_computed_refs(item.value, known_names))
            elif isinstance(item, ComputedFormulaOutputs):
                extra_use_keys.append(dump(item.use))
                for param in item.use.parameters.values():
                    if not isinstance(param, (int, float)):
                        extra_use_keys.extend(dump(u) for u in _iter_value_spec_formula_uses(param))
                        pending.extend(_iter_value_spec_computed_refs(param, known_names))
                if item.fallback is not None and not isinstance(item.fallback, (int, float)):
                    extra_use_keys.extend(dump(u) for u in _iter_value_spec_formula_uses(item.fallback))
                    pending.extend(_iter_value_spec_computed_refs(item.fallback, known_names))
    return compute_defs, tuple(dict.fromkeys(extra_use_keys))


def condition_fingerprint(
    config: RouteNode,
    rule: RouteRule,
    snapshots: Mapping[str, FormulaSnapshot],
    *,
    steps: Sequence[Step] = (),
    node_id: str | None = None,
) -> str:
    """
    计算单条规则判断依据的规范 SHA-256 指纹；仅包含条件树、确认与放行设置、
    依赖公式的实际内容、引用的上游计算字段定义与节点显式单元范围，不包含展示名称、画布坐标与其他分支。

    :param config: 所属条件分流节点配置。
    :param rule: 目标普通规则。
    :param snapshots: 本轮固定的公式引用键到快照的映射。
    :param steps: 可选当前入口拓扑步骤，用于追踪上游计算节点的传递定义与公式依赖。
    :param node_id: 可选当前条件分流节点标识，用于限定上游计算节点范围。
    :return: 64 位小写十六进制指纹字符串。
    """
    compute_defs, compute_formula_uses = _collect_upstream_compute_basis(rule, steps, node_id)
    all_use_keys = sorted(set(_rule_formula_uses(rule)) | set(compute_formula_uses))
    formula_contents: dict[str, object] = {}
    for use_key in all_use_keys:
        snap = snapshots.get(use_key)
        if snap is None:
            continue
        defn = snap.definition
        formula_contents[use_key] = {
            "formula_id": defn.formula_id,
            "text": defn.text,
            "parameters": sorted((p.name, p.kind, p.default, p.minimum, p.maximum) for p in defn.parameters),
            "outputs": [(o.name, o.kind) for o in defn.outputs],
        }
    conf = rule.confirmation
    conf_basis = {
        "mode": conf.mode,
        "count": conf.count if conf.mode == "consecutive_count" else 1,
        "seconds": conf.seconds if conf.mode == "duration_seconds" else 0,
    }
    payload: dict[str, object] = {
        "condition": to_jsonable_python(rule.condition),
        "confirmation": conf_basis,
        "pass_mode": rule.pass_mode,
        "unit_ids": sorted(config.unit_ids),
        "formulas": formula_contents,
    }
    if compute_defs:
        payload["computed_fields"] = compute_defs
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def crossed_lunch_break(prev_at: datetime, now: datetime) -> bool:
    """
    判断同日两次观测之间是否跨越了 A 股北京时间午休边界（11:30–13:00）。

    :param prev_at: 上次观测时间。
    :param now: 本次观测时间。
    :return: 跨日或跨越午休段时返回 True。
    """
    p = prev_at.astimezone(BEIJING)
    n = now.astimezone(BEIJING)
    if p.date() != n.date():
        return True
    if p.time() < _LUNCH_START and n.time() >= _LUNCH_START:
        return True
    return _LUNCH_START <= p.time() < _LUNCH_END and n.time() >= _LUNCH_END


@dataclass(frozen=True)
class RawRouteDecision:
    """
    条件历史门控前的单个评估主体（证券或单元+证券）的原始判断快照。
    """

    member: Member
    evaluations: tuple[RuleEvaluation, ...]
    matched_data_backed: Mapping[str, bool]
    unknowns: Mapping[str, Problem]
    fallback_data_backed: bool


@dataclass(frozen=True)
class RouteGatingInput:
    """
    供原子发布事务在短事务内执行条件历史门控的纯数据输入。
    """

    eval_rows: tuple[Member, ...]
    decisions: Mapping[Subject, RawRouteDecision]
    upstream_skipped: Mapping[Subject, Member]
    per_unit: bool


@dataclass(frozen=True)
class GatedRouteOutcome:
    """
    条件历史门控完成后的最终按出口交付清单与待持久化历史记录。
    """

    by_port: dict[str, tuple[Member, ...]]
    skipped: tuple[Member, ...]
    incomputable: tuple[Member, ...]
    upstream_skipped: tuple[Member, ...]
    skipped_by_port: dict[str, tuple[Member, ...]]
    history_updates: tuple[ConditionHistoryRecord, ...]


def _subject_unit_key(subject: Subject, per_unit: bool) -> tuple[str, Security]:
    if isinstance(subject, PositionKey):
        return (subject.unit_id if per_unit else ""), subject.security
    return "", subject


def _step_rule_history(
    *,
    workflow_id: str,
    node_id: str,
    rule: RouteRule,
    fingerprint: str,
    unit_id: str,
    security: Security,
    trading_date: date,
    observed_at: datetime,
    status: Literal["matched", "not_matched", "not_computable"],
    prev: ConditionHistoryRecord | None,
) -> tuple[ConditionHistoryRecord, bool | None, int | None, float | None, str | None]:
    if (
        prev is not None
        and prev.last_observed_at is not None
        and crossed_lunch_break(prev.last_observed_at, observed_at)
    ):
        base_streak = 0
        base_started_at = None
        passed_in_streak = prev.passed_in_streak
        seen_not_matched = prev.seen_not_matched
    elif prev is not None:
        base_streak = prev.streak_count
        base_started_at = prev.streak_started_at
        passed_in_streak = prev.passed_in_streak
        seen_not_matched = prev.seen_not_matched
    else:
        base_streak = 0
        base_started_at = None
        passed_in_streak = False
        seen_not_matched = False

    if status == "not_matched":
        return (
            ConditionHistoryRecord(
                workflow_id,
                node_id,
                rule.port_id,
                fingerprint,
                unit_id,
                security,
                trading_date,
                streak_count=0,
                streak_started_at=None,
                last_observed_at=observed_at,
                last_status="not_matched",
                passed_in_streak=False,
                seen_not_matched=True,
            ),
            None,
            0,
            None,
            None,
        )

    if status == "not_computable":
        return (
            ConditionHistoryRecord(
                workflow_id,
                node_id,
                rule.port_id,
                fingerprint,
                unit_id,
                security,
                trading_date,
                streak_count=0,
                streak_started_at=None,
                last_observed_at=observed_at,
                last_status="not_computable",
                passed_in_streak=passed_in_streak,
                seen_not_matched=seen_not_matched,
            ),
            None,
            0,
            None,
            None,
        )

    new_streak = base_streak + 1
    new_started_at = base_started_at if (base_streak > 0 and base_started_at is not None) else observed_at
    elapsed = max(0.0, (observed_at - new_started_at).total_seconds())
    conf = rule.confirmation
    if conf.mode == "immediate":
        confirmed = True
    elif conf.mode == "consecutive_count":
        confirmed = new_streak >= conf.count
    else:
        confirmed = elapsed >= conf.seconds

    hold_reason: str | None = None
    if not confirmed:
        passed = False
        new_passed_in_streak = passed_in_streak
        if conf.mode == "consecutive_count":
            hold_reason = f"连续满足 {new_streak}/{conf.count} 次，尚未确认"
        else:
            hold_reason = f"持续满足 {int(elapsed)}/{conf.seconds} 秒，尚未确认"
    elif rule.pass_mode == "every_match":
        passed = True
        new_passed_in_streak = True
    elif rule.pass_mode == "first_match":
        if not passed_in_streak:
            passed = True
            new_passed_in_streak = True
        else:
            passed = False
            new_passed_in_streak = True
            hold_reason = "本段满足期间已放行过"
    else:
        if seen_not_matched and not passed_in_streak:
            passed = True
            new_passed_in_streak = True
        elif not seen_not_matched:
            passed = False
            new_passed_in_streak = passed_in_streak
            hold_reason = "严格穿越须先观察到明确不满足"
        else:
            passed = False
            new_passed_in_streak = True
            hold_reason = "本段满足期间已放行过"

    return (
        ConditionHistoryRecord(
            workflow_id,
            node_id,
            rule.port_id,
            fingerprint,
            unit_id,
            security,
            trading_date,
            streak_count=new_streak,
            streak_started_at=new_started_at,
            last_observed_at=observed_at,
            last_status="matched",
            passed_in_streak=new_passed_in_streak,
            seen_not_matched=seen_not_matched,
        ),
        passed,
        new_streak,
        elapsed if conf.mode == "duration_seconds" else None,
        hold_reason,
    )


def apply_route_gating(
    *,
    workflow_id: str,
    node_id: str,
    config: RouteNode,
    gating: RouteGatingInput,
    fingerprints: Mapping[str, str],
    existing_by_port: Mapping[str, Mapping[tuple[str, Security], ConditionHistoryRecord]],
    observed_at: datetime,
    trading_date: date,
    collapse: Callable[[Iterable[Member]], tuple[Member, ...]],
) -> GatedRouteOutcome:
    """
    在短写事务内对单次条件分流求值结果执行确认与放行门控，产出最终按出口成员及待持久化条件历史。

    互斥命中但未确认或已放行者仍在本规则处停止，不落入后续规则或兜底「其他」；
    本轮缺席或未被评估到的历史连续记录会被打断并保留已放行状态。
    """
    independent = config.match_mode == "independent"
    rules_by_port = {rule.port_id: rule for rule in config.rules}
    evaluated_keys_by_port: dict[str, set[tuple[str, Security]]] = {
        rule.port_id: set() for rule in config.rules if rule_is_stateful(rule)
    }
    updates: dict[tuple[str, str, Security], ConditionHistoryRecord] = {}

    routed: dict[str, list[Member]] = {rule.port_id: [] for rule in config.rules}
    routed[ROUTE_OTHER_PORT_ID] = []
    skipped_list: list[Member] = []
    incomputable_list: list[Member] = []
    skipped_by_port: dict[str, list[Member]] = {port_id: [] if independent else skipped_list for port_id in routed}

    for m in gating.eval_rows:
        sub = m.subject
        if sub in gating.upstream_skipped:
            skipped_list.append(gating.upstream_skipped[sub])
            if independent:
                for skipped in skipped_by_port.values():
                    skipped.append(m)
            continue
        decision = gating.decisions[sub]
        unit_id, sec = _subject_unit_key(sub, gating.per_unit)

        gated_evals: list[RuleEvaluation] = []
        passed_ports: dict[str, bool] = {}
        any_rule_matched = bool(decision.matched_data_backed)

        for ev in decision.evaluations:
            rule = rules_by_port[ev.port_id]
            if not rule_is_stateful(rule):
                if ev.status == "matched":
                    gated_evals.append(replace(ev, passed=True))
                    if ev.port_id in decision.matched_data_backed:
                        passed_ports[ev.port_id] = decision.matched_data_backed[ev.port_id]
                else:
                    gated_evals.append(ev)
                continue

            if ev.status == "not_evaluated":
                gated_evals.append(ev)
                continue

            fp = fingerprints[ev.port_id]
            port_existing = existing_by_port.get(ev.port_id, {})
            prev = updates.get((ev.port_id, unit_id, sec)) or port_existing.get((unit_id, sec))
            evaluated_keys_by_port[ev.port_id].add((unit_id, sec))
            next_rec, passed, streak_count, elapsed_seconds, hold_reason = _step_rule_history(
                workflow_id=workflow_id,
                node_id=node_id,
                rule=rule,
                fingerprint=fp,
                unit_id=unit_id,
                security=sec,
                trading_date=trading_date,
                observed_at=observed_at,
                status=ev.status,
                prev=prev,
            )
            updates[(ev.port_id, unit_id, sec)] = next_rec
            gated_evals.append(
                replace(
                    ev,
                    passed=passed,
                    streak_count=streak_count,
                    elapsed_seconds=elapsed_seconds,
                    hold_reason=hold_reason,
                )
            )
            if ev.status == "matched" and passed is True and ev.port_id in decision.matched_data_backed:
                passed_ports[ev.port_id] = decision.matched_data_backed[ev.port_id]

        cur = replace(decision.member, evaluations=tuple(gated_evals))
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
                if not any_rule_matched:
                    skipped_by_port[ROUTE_OTHER_PORT_ID].append(final_m)
        elif not any_rule_matched:
            passed_ports[ROUTE_OTHER_PORT_ID] = decision.fallback_data_backed

        for port_id, data_backed in passed_ports.items():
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

    for port_id, evaluated_keys in evaluated_keys_by_port.items():
        port_existing = existing_by_port.get(port_id, {})
        for (unit_id, sec), prev in port_existing.items():
            if (unit_id, sec) in evaluated_keys:
                continue
            if prev.streak_count > 0 or prev.streak_started_at is not None:
                updates[(port_id, unit_id, sec)] = replace(
                    prev,
                    streak_count=0,
                    streak_started_at=None,
                    last_observed_at=observed_at,
                    last_status="absent",
                )

    history_updates = tuple(updates.values())
    if gating.per_unit:
        return GatedRouteOutcome(
            by_port={port_id: collapse(members) for port_id, members in routed.items()},
            skipped=collapse(skipped_list),
            incomputable=collapse(incomputable_list),
            upstream_skipped=collapse(gating.upstream_skipped.values()),
            skipped_by_port={port_id: collapse(items) for port_id, items in skipped_by_port.items()},
            history_updates=history_updates,
        )
    return GatedRouteOutcome(
        by_port={port_id: tuple(members) for port_id, members in routed.items()},
        skipped=tuple(skipped_list),
        incomputable=tuple(incomputable_list),
        upstream_skipped=tuple(gating.upstream_skipped.values()),
        skipped_by_port={port_id: tuple(items) for port_id, items in skipped_by_port.items()},
        history_updates=history_updates,
    )
