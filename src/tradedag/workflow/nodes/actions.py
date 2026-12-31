from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from tradedag_sdk.data import Stamp
from tradedag_sdk.types import PositionKey, Problem, Rejected, Security, Subject

from tradedag.formula.models import FormulaSnapshot, SetStatSummary
from tradedag.trading.models import Intent, OpenOrderSnapshot, SubmissionPermissions, is_direct_plan_time_price_spec
from tradedag.watchlist.models import (
    WatchlistDiff,
    WatchlistSkippedMember,
    WatchlistSnapshotField,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
)

from ..models import (
    CancelActionOutcome,
    CancelNode,
    Member,
    MemberCancelAction,
    Node,
    NodeResult,
    OrderScope,
    PositionLimitActionRecord,
    PositionLimitDuration,
    PositionLimitNode,
    PositionLimitOperation,
    TradeNode,
    WatchlistWriteNode,
)
from .common import (
    BatchEvaluator,
    Evidence,
    NodeEvalEnv,
    NodeExecution,
    PortDelivery,
    RoundCache,
    TradePriceEvaluation,
    evaluate_operand,
    identity,
    value_spec_is_realtime,
    value_spec_uses_position,
)


def trade_member_units(config: TradeNode, member: Member) -> tuple[str, ...]:
    """
    确定交易节点针对单个输入成员的目标交易单元列表，供节点求值与意图展开共用。
    """
    if config.unit_scope == "fixed":
        return config.unit_ids
    if member.unit_ids:
        return member.unit_ids
    if member.holdings:
        return tuple(dict.fromkeys(holding.unit_id for holding in member.holdings))
    if isinstance(member.subject, PositionKey):
        return (member.subject.unit_id,)
    return ()


def calculate_trade_pricing(
    env: NodeEvalEnv,
    node_id: str,
    config: TradeNode,
    rows: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> dict[PositionKey, TradePriceEvaluation]:
    """
    为采用字段或公式定价的交易节点求值基础价格，并区分实时行情定价与已固定的上游字段。
    """
    spec = config.rule.pricing.value
    if config.rule.pricing.mode != "value" or spec is None or is_direct_plan_time_price_spec(spec) or not rows:
        return {}
    computed_names = frozenset(cv.name for m in rows for cv in m.computed_fields)
    is_realtime = value_spec_is_realtime(spec, snapshots, env.formulas, computed_names)
    per_unit = value_spec_uses_position(spec)
    eval_rows: list[Member] = []
    pos_to_subject: list[tuple[PositionKey, Subject]] = []
    seen_subjects: set[Subject] = set()
    for m in rows:
        target_units = trade_member_units(config, m)
        if not target_units:
            continue
        if per_unit:
            by_uid = {h.unit_id: h for h in m.holdings}
            for uid in target_units:
                pos = PositionKey(uid, m.security)
                pos_to_subject.append((pos, pos))
                if pos not in seen_subjects:
                    seen_subjects.add(pos)
                    holding = by_uid.get(uid)
                    uid_orders = tuple(o for o in m.open_orders if o.unit_id == uid)
                    eval_rows.append(
                        replace(
                            m,
                            subject=pos,
                            unit_ids=(uid,),
                            holdings=(holding,) if holding is not None else (),
                            open_orders=uid_orders,
                            shares=holding.shares if holding is not None else None,
                        )
                    )
        else:
            if m.subject not in seen_subjects:
                seen_subjects.add(m.subject)
                eval_rows.append(m)
            pos_to_subject.extend((PositionKey(uid, m.security), m.subject) for uid in target_units)

    if not eval_rows:
        return {}
    evaluator = BatchEvaluator(env, node_id, tuple(eval_rows), cache, evidence, ttl, check)
    active = [m for m in eval_rows if m.subject not in evaluator.skipped]
    evaluated = evaluate_operand(spec, active, evaluator, snapshots, rank_data_backed=rank_data_backed)
    evaluator.finalize_evidence(sub for sub, res in evaluated.items() if res.problem is None)

    by_subject: dict[Subject, TradePriceEvaluation] = {}
    now = env.clock.now()
    for m in eval_rows:
        sub = m.subject
        if sub in evaluator.skipped:
            prob = evaluator.skipped[sub].problem
            by_subject[sub] = TradePriceEvaluation(
                None, (), is_realtime, None, prob.message if prob else "定价依据缺失"
            )
            continue
        res = evaluated[sub]
        if res.problem is not None or res.value is None:
            by_subject[sub] = TradePriceEvaluation(
                None,
                (),
                is_realtime,
                None,
                res.problem.message if res.problem else "字段或公式定价结果缺失",
            )
            continue
        if not math.isfinite(res.value) or res.value <= 0:
            by_subject[sub] = TradePriceEvaluation(None, (), is_realtime, None, "字段或公式定价结果非正数或无效")
            continue
        proof = evaluator.member_evidence[sub]
        input_ids = tuple(proof.stamps.keys())
        observed_at = min((stamp.received_at for stamp in proof.stamps.values()), default=now) if is_realtime else None
        by_subject[sub] = TradePriceEvaluation(
            Decimal(str(res.value)),
            input_ids,
            is_realtime,
            observed_at,
        )
    return {pos: by_subject[sub] for pos, sub in pos_to_subject if sub in by_subject}


def evaluate_trade_sizing(
    env: NodeEvalEnv,
    node_id: str,
    config: TradeNode,
    rows: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool = True,
) -> dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]:
    """
    在交易节点阶段求值数量、金额、比例及最小调整差额等 ValueSpec；单股失败留给规划层记录跳过原因，公共失败上抛。
    """
    val_spec = config.sizing.value
    min_spec = config.sizing.min_delta
    if val_spec is None and min_spec is None:
        return {}

    valid_rows = [m for m in rows if m.problem is None and not m.trade_restricted]
    if not valid_rows:
        return {}

    expanded: list[Member] = []
    seen_pairs: set[tuple[Security, str]] = set()
    for m in valid_rows:
        target_units = trade_member_units(config, m)
        by_uid = {h.unit_id: h for h in m.holdings}
        for uid in target_units:
            pair = (m.security, uid)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            holding = by_uid.get(uid)
            expanded.append(
                replace(
                    m,
                    subject=PositionKey(uid, m.security),
                    unit_ids=(uid,),
                    holdings=(holding,) if holding is not None else (),
                    shares=holding.shares if holding is not None else None,
                )
            )
    if not expanded:
        return {}

    evaluator = BatchEvaluator(env, node_id, tuple(expanded), cache, evidence, ttl, check)
    active = [m for m in expanded if m.subject not in evaluator.skipped]
    current_member = {m.subject: m for m in active}
    sizing_vals: dict[Subject, Decimal | None] = {m.subject: None for m in active}
    min_vals: dict[Subject, Decimal | None] = {m.subject: None for m in active}
    problems: dict[Subject, str | None] = {m.subject: None for m in active}

    if val_spec is not None and active:
        evaluated = evaluate_operand(
            val_spec,
            [current_member[m.subject] for m in active],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        for m in active:
            res = evaluated[m.subject]
            current_member[m.subject] = res.member
            if res.problem is not None or res.value is None or not math.isfinite(res.value):
                problems[m.subject] = (
                    res.problem.message if res.problem is not None else "交易数量或金额依据缺失或不可计算"
                )
            else:
                sizing_vals[m.subject] = Decimal(str(res.value))

    if min_spec is not None and active:
        evaluated_min = evaluate_operand(
            min_spec,
            [current_member[m.subject] for m in active],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        for m in active:
            res = evaluated_min[m.subject]
            current_member[m.subject] = res.member
            if problems[m.subject] is not None:
                continue
            if res.problem is not None or res.value is None or not math.isfinite(res.value):
                problems[m.subject] = (
                    res.problem.message if res.problem is not None else "调仓最小调整差额阈值依据缺失或不可计算"
                )
            else:
                min_vals[m.subject] = Decimal(str(res.value))

    evaluator.finalize_evidence(m.subject for m in active if problems[m.subject] is None)
    results: dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]] = {}
    for m in active:
        assert isinstance(m.subject, PositionKey)
        results[(m.subject.security, m.subject.unit_id)] = (
            sizing_vals[m.subject],
            min_vals[m.subject],
            problems[m.subject],
        )
    return results


def build_trade_intents(
    node: Node,
    state: NodeResult,
    sequence: int,
    member: Member,
    *,
    pricing_by_pos: Mapping[tuple[str, PositionKey], TradePriceEvaluation] | None = None,
    evaluated: Mapping[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]],
    batch_sizes: Counter[str],
) -> tuple[Intent, ...]:
    """
    将交易节点单个合格成员按目标交易单元展开为有序 Intent 列表。
    """
    cfg = node.config
    assert isinstance(cfg, TradeNode)
    target_units = trade_member_units(cfg, member)
    if not target_units:
        return ()
    intents: list[Intent] = []
    for uid in target_units:
        pos = PositionKey(uid, member.security)
        ev = pricing_by_pos.get((node.node_id, pos)) if pricing_by_pos is not None else None
        val, min_val, problem = evaluated.get((member.security, uid), (None, None, None))
        intents.append(
            Intent(
                identity(),
                state.result_id,
                node.node_id,
                sequence,
                pos,
                cfg.action,
                cfg.sizing,
                cfg.rule,
                state.deadline,
                deadline_reason=state.deadline_reason,
                resolved_base_price=ev.base_price if ev is not None else None,
                pricing_input_ids=ev.input_ids if ev is not None else (),
                pricing_realtime=ev.realtime if ev is not None else None,
                pricing_observed_at=ev.observed_at if ev is not None else None,
                pricing_error=ev.error if ev is not None else None,
                sizing_value=val,
                min_delta_value=min_val,
                batch_size=batch_sizes[uid] or None,
                max_buy_count=cfg.max_buy_count if cfg.action == "buy" else None,
                sizing_problem=problem,
            )
        )
    return tuple(intents)


def evaluate_trade_node(
    env: NodeEvalEnv,
    node_id: str,
    config: TradeNode,
    members: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    *,
    rank_data_backed: bool,
    trade_pricing: dict[tuple[str, PositionKey], TradePriceEvaluation],
    trade_sizing: dict[str, dict[tuple[Security, str], tuple[Decimal | None, Decimal | None, str | None]]],
) -> NodeExecution:
    """
    评估交易节点：校验交易资格与单元归属、求值动态数量与动态定价，产出合格成员与拦截清单。
    """
    trade_sizing[node_id] = evaluate_trade_sizing(
        env,
        node_id,
        config,
        members,
        snapshots,
        cache,
        evidence,
        ttl,
        check,
        rank_data_backed=rank_data_backed,
    )
    inherit_units = config.unit_scope == "inherit"
    missing_units = (
        tuple(
            replace(
                m,
                problem=Problem(
                    "missing_input",
                    "该证券无交易单元归属，无法沿用输入归属生成交易意图",
                    node_id=node_id,
                    subject=m.subject,
                ),
            )
            for m in members
            if m.problem is None
            and not m.trade_restricted
            and not m.unit_ids
            and not m.holdings
            and not isinstance(m.subject, PositionKey)
        )
        if inherit_units
        else ()
    )
    result = tuple(
        m
        for m in members
        if m.problem is None
        and not m.trade_restricted
        and (not inherit_units or bool(m.unit_ids) or bool(m.holdings) or isinstance(m.subject, PositionKey))
    )
    restricted = tuple(
        replace(
            m,
            problem=Problem(
                "blocked",
                "成员来自不可计算出口且未经有效替代判断，不得生成交易意图",
                node_id=node_id,
                subject=m.subject,
            ),
        )
        for m in members
        if m.problem is None and m.trade_restricted
    )
    skipped = tuple(m for m in members if m.problem is not None) + restricted + missing_units
    price_spec = config.rule.pricing.value
    if (
        result
        and config.rule.pricing.mode == "value"
        and price_spec is not None
        and not is_direct_plan_time_price_spec(price_spec)
    ):
        evaluated = calculate_trade_pricing(
            env,
            node_id,
            config,
            result,
            snapshots,
            cache,
            evidence,
            ttl,
            check,
            rank_data_backed=rank_data_backed,
        )
        for pos, ev in evaluated.items():
            trade_pricing[node_id, pos] = ev
    if skipped and not result:
        status: Literal["succeeded", "partial", "not_computable", "failed"] = "not_computable"
        problem = skipped[0].problem
    else:
        status = "partial" if skipped else "succeeded"
        problem = None
    return NodeExecution(
        status,
        (PortDelivery("", result, skipped),),
        problem,
        skipped_total=len(skipped),
    )


def evaluate_watchlist_write(
    *,
    node_id: str,
    config: WatchlistWriteNode,
    upstream: tuple[Member, ...],
    evidence: Evidence,
    now: datetime,
    day: date,
    writer: Callable[
        [
            str,
            str,
            WatchlistWriteOperation,
            Sequence[WatchlistWriteEntry],
            bool,
            Sequence[WatchlistSkippedMember],
            datetime,
            datetime,
        ],
        tuple[WatchlistDiff, str],
    ],
) -> NodeExecution:
    """
    组装上游确定成员与捕获字段，校验覆盖保护规则并通过环境写入回调更新目标股票池。
    """
    definite = tuple(m for m in upstream if m.problem is None)
    unknown = tuple(m for m in upstream if m.problem is not None)

    if config.operation == "replace" and unknown:
        prob = Problem(
            "insufficient_evidence",
            f"存在 {len(unknown)} 只归属未知股票，本次覆盖失败并保留原股票池",
            node_id=node_id,
        )
        return NodeExecution(
            "failed",
            (PortDelivery("", (), unknown),),
            problem=prob,
            total=0,
            skipped_total=len(unknown),
        )

    capture_set = frozenset(name.strip() for name in config.capture_fields if name.strip())
    entries: list[WatchlistWriteEntry] = []
    for m in definite:
        by_name: dict[str, WatchlistSnapshotField] = {}
        for cv in m.computed_fields:
            if capture_set and cv.name not in capture_set:
                continue
            by_name[cv.name] = WatchlistSnapshotField(
                name=cv.name,
                value=cv.value,
                unit=cv.unit,
                computed_at=cv.computed_at,
                problem=cv.problem,
                source_node_id=cv.source_node_id,
                source_node_name=cv.source_node_name,
            )
        snap_fields = (
            tuple(by_name[name] for name in config.capture_fields if name in by_name)
            if capture_set
            else tuple(by_name.values())
        )
        entries.append(
            WatchlistWriteEntry(
                security=m.security,
                source_ids=m.source_ids,
                entry_rank=m.rank,
                entry_score=m.score,
                snapshot_fields=snap_fields,
            )
        )
    skipped_members = tuple(
        WatchlistSkippedMember(
            security=m.security,
            problem=m.problem or Problem("missing_input", "归属未知", node_id=node_id, subject=m.subject),
        )
        for m in unknown
    )
    diff, stamp_source = writer(
        node_id,
        config.watchlist_id,
        config.operation,
        entries,
        config.update_existing,
        skipped_members,
        now,
        evidence.deadline,
    )
    evidence.add(Stamp(identity(), now, None, day, stamp_source))
    if unknown and not definite:
        status: Literal["succeeded", "partial", "not_computable", "failed"] = "not_computable"
        prob = unknown[0].problem
    elif unknown:
        status = "partial"
        prob = None
    else:
        status = "succeeded"
        prob = None
    return NodeExecution(
        status,
        (PortDelivery("", definite, unknown),),
        problem=prob,
        total=len(definite),
        skipped_total=len(unknown),
        watchlist_diff=diff,
    )


def evaluate_cancel_node(
    *,
    node_id: str,
    workflow_id: str,
    config: CancelNode,
    incoming: tuple[Member, ...],
    evidence: Evidence,
    now: datetime,
    day: date,
    result_seconds: int,
    prepare_perms: Callable[[str, datetime], SubmissionPermissions | None],
    list_open_orders: Callable[
        [tuple[str, ...], str | None, Literal["buy", "sell"] | None], tuple[OpenOrderSnapshot, ...]
    ],
    cancel_order: Callable[
        [str, OrderScope, OpenOrderSnapshot, SubmissionPermissions | None, datetime, float],
        tuple[CancelActionOutcome, str | None],
    ],
    stamp_source: str,
) -> NodeExecution:
    """
    按单元归属、方向与范围筛选在途委托并通过环境回调执行真实撤单、预览或回测撤单。
    """
    inherit_units = config.unit_scope == "inherit"
    valid_members: list[Member] = []
    skipped: list[Member] = []
    for m in incoming:
        if m.problem is not None:
            skipped.append(m)
        elif m.trade_restricted:
            skipped.append(
                replace(
                    m,
                    problem=Problem(
                        "blocked",
                        "成员来自不可计算出口且未经有效替代判断，不得执行撤单",
                        node_id=node_id,
                        subject=m.subject,
                    ),
                )
            )
        elif inherit_units and not (m.unit_ids or m.holdings or m.open_orders or isinstance(m.subject, PositionKey)):
            skipped.append(
                replace(
                    m,
                    problem=Problem(
                        "missing_input",
                        "该证券无交易单元归属，无法沿用输入归属执行撤单",
                        node_id=node_id,
                        subject=m.subject,
                    ),
                )
            )
        else:
            valid_members.append(m)

    if not valid_members:
        status: Literal["succeeded", "partial", "not_computable", "failed"] = (
            "not_computable" if skipped else "succeeded"
        )
        return NodeExecution(
            status,
            (PortDelivery("", (), tuple(skipped)),),
            skipped[0].problem if skipped else None,
            skipped_total=len(skipped),
        )

    member_target_units: dict[tuple[str, str], tuple[str, ...]] = {}
    all_unit_ids: list[str] = []
    for m in valid_members:
        if inherit_units:
            uids = (
                m.unit_ids
                or tuple(dict.fromkeys([*(o.unit_id for o in m.open_orders), *(h.unit_id for h in m.holdings)]))
                or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
            )
        else:
            uids = config.unit_ids
        member_target_units[(m.security.market, m.security.code)] = uids
        for uid in uids:
            if uid not in all_unit_ids:
                all_unit_ids.append(uid)

    perms = prepare_perms(node_id, now)
    open_orders = list_open_orders(
        tuple(all_unit_ids),
        workflow_id if config.scope == "current_workflow" else None,
        config.side,
    )

    actions_by_sec: dict[tuple[str, str], list[MemberCancelAction]] = {}
    for o in open_orders:
        sec_key = (o.security.market, o.security.code)
        target_uids = member_target_units.get(sec_key)
        if not target_uids or o.unit_id not in target_uids:
            continue
        wait_s = max(0.0, (now - o.submitted_at).total_seconds())
        outcome, reason = cancel_order(node_id, config.scope, o, perms, now, wait_s)
        actions_by_sec.setdefault(sec_key, []).append(
            MemberCancelAction(
                order_id=o.order_id,
                plan_id=o.plan_id,
                workflow_id=o.workflow_id,
                source_node_id=o.source_node_id,
                unit_id=o.unit_id,
                environment=o.environment,
                side=o.side,
                order_price=o.order_price,
                order_shares=o.order_shares,
                filled_shares=o.filled_shares,
                remaining_shares=o.remaining_shares,
                wait_seconds=wait_s,
                outcome=outcome,
                reason=reason,
            )
        )

    evidence.add(Stamp(identity(), now, None, day, stamp_source), result_seconds)
    delivered = tuple(
        replace(m, cancel_actions=tuple(actions_by_sec.get((m.security.market, m.security.code), ())))
        for m in valid_members
    )
    return NodeExecution(
        "partial" if skipped else "succeeded",
        (PortDelivery("", delivered, tuple(skipped)),),
        None,
        total=len(delivered),
        skipped_total=len(skipped),
    )


def evaluate_position_limit_node(
    env: NodeEvalEnv,
    *,
    node_id: str,
    config: PositionLimitNode,
    has_in_edge: bool,
    incoming: tuple[Member, ...],
    snapshots: Mapping[str, FormulaSnapshot],
    cache: RoundCache,
    evidence: Evidence,
    ttl: int,
    check: Callable[[], None],
    now: datetime,
    day: date,
    apply_limit: Callable[
        [str, str, Decimal, PositionLimitDuration, PositionLimitOperation, date, datetime],
        PositionLimitActionRecord,
    ],
    rank_data_backed: bool = True,
) -> NodeExecution:
    """
    评估设置单元仓位节点：按触发模式确定目标单元集合、逐目标单元求值并校验目标比例（[0, 1]），
    随后通过环境回调写入或预览总仓位上限。
    """
    valid_members: list[Member] = []
    skipped: list[Member] = []
    if has_in_edge:
        inherit_units = config.unit_scope == "inherit"
        for m in incoming:
            if m.problem is not None:
                skipped.append(m)
            elif m.trade_restricted:
                skipped.append(
                    replace(
                        m,
                        problem=Problem(
                            "blocked",
                            "成员来自不可计算出口且未经有效替代判断，不得调整单元总仓位上限",
                            node_id=node_id,
                            subject=m.subject,
                        ),
                    )
                )
            elif inherit_units and not (
                m.unit_ids or m.holdings or m.open_orders or isinstance(m.subject, PositionKey)
            ):
                skipped.append(
                    replace(
                        m,
                        problem=Problem(
                            "missing_input",
                            "该证券无交易单元归属，无法沿用输入归属调整单元总仓位上限",
                            node_id=node_id,
                            subject=m.subject,
                        ),
                    )
                )
            else:
                valid_members.append(m)
        if not valid_members:
            status: Literal["succeeded", "partial", "not_computable", "failed"] = (
                "not_computable" if skipped else "succeeded"
            )
            return NodeExecution(
                status,
                (PortDelivery("", (), tuple(skipped)),),
                skipped[0].problem if skipped else None,
                total=0,
                skipped_total=len(skipped),
                position_limit_actions=(),
            )
        if inherit_units:
            seen_uids: list[str] = []
            for m in valid_members:
                uids = (
                    m.unit_ids
                    or tuple(dict.fromkeys([*(h.unit_id for h in m.holdings), *(o.unit_id for o in m.open_orders)]))
                    or ((m.subject.unit_id,) if isinstance(m.subject, PositionKey) else ())
                )
                for uid in uids:
                    if uid not in seen_uids:
                        seen_uids.append(uid)
            target_units = tuple(seen_uids)
        else:
            target_units = config.unit_ids
    else:
        target_units = config.unit_ids

    if not target_units:
        return NodeExecution(
            "succeeded",
            (PortDelivery("", tuple(valid_members), tuple(skipped)),),
            None,
            total=len(valid_members),
            skipped_total=len(skipped),
            position_limit_actions=(),
        )

    probe_security = Security("SH", "000000")
    uses_pos = has_in_edge and value_spec_uses_position(config.value)
    set_stats: list[SetStatSummary] = []
    targets: list[tuple[str, Decimal]] = []
    for uid in target_units:
        probe = Member(
            PositionKey(uid, probe_security),
            (),
            (),
            None,
            None,
            None,
            None,
            unit_ids=(uid,),
        )
        if has_in_edge:
            if uses_pos:
                raw_rows = tuple(
                    replace(
                        m,
                        subject=PositionKey(uid, m.security),
                        unit_ids=(uid,),
                        holdings=tuple(h for h in m.holdings if h.unit_id == uid),
                        open_orders=tuple(o for o in m.open_orders if o.unit_id == uid),
                    )
                    for m in incoming
                )
            else:
                raw_rows = incoming
        else:
            raw_rows = (probe,)
        evaluator = BatchEvaluator(
            env,
            node_id,
            (probe,),
            cache,
            evidence,
            ttl,
            check,
            raw_input_rows=raw_rows,
            per_unit=False,
        )
        evaluated = evaluate_operand(
            config.value,
            [probe],
            evaluator,
            snapshots,
            rank_data_backed=rank_data_backed,
        )
        set_stats.extend(evaluator.set_stat_summaries())
        res = evaluated[probe.subject]
        if res.problem is not None or res.value is None:
            prob = res.problem or Problem("missing_input", "无法求值目标总仓位比例", node_id=node_id)
            raise Rejected(replace(prob, node_id=node_id))
        if isinstance(res.value, bool) or not math.isfinite(res.value) or res.value < 0.0 or res.value > 1.0:
            raise Rejected(Problem("invalid", "目标总仓位比例须在 0% 到 100% 之间", node_id=node_id))
        target_pct = Decimal(str(res.value))
        if not target_pct.is_finite() or target_pct < Decimal(0) or target_pct > Decimal(1):
            raise Rejected(Problem("invalid", "目标总仓位比例须在 0% 到 100% 之间", node_id=node_id))
        evaluator.finalize_evidence((probe.subject,))
        targets.append((uid, target_pct))

    actions = tuple(
        apply_limit(node_id, uid, target_pct, config.duration, config.operation, day, now)
        for uid, target_pct in targets
    )
    evidence.add(Stamp(identity(), now, None, day, "ledger.position_limit"))
    return NodeExecution(
        "partial" if skipped else "succeeded",
        (PortDelivery("", tuple(valid_members), tuple(skipped)),),
        None,
        total=len(valid_members) if has_in_edge else len(actions),
        skipped_total=len(skipped),
        set_stats=tuple(set_stats),
        position_limit_actions=actions,
    )


__all__ = [
    "build_trade_intents",
    "calculate_trade_pricing",
    "evaluate_cancel_node",
    "evaluate_position_limit_node",
    "evaluate_trade_node",
    "evaluate_trade_sizing",
    "evaluate_watchlist_write",
    "trade_member_units",
]
