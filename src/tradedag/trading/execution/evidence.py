"""
同一原单的证据合并：区分已报告累计与逐笔可记账事实，迟到明细补足前不释放余量。
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from tradedag_sdk.types import BEIJING, Problem, Rejected

from tradedag.kernel.rules import fill_amount_in_yuan
from tradedag.kernel.tx import WriteTx
from tradedag.trading.execution._sql import ExecutionStore
from tradedag.trading.models import (
    BookedFill,
    Ledger,
    Order,
    OrderFillNotification,
    OrderLifecycleNotification,
    OrderTerminalNotification,
    Plan,
    TerminalOrderEvidence,
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise Rejected(Problem("invalid", message))


def _amount_matches(plan: Plan, shares: int, amount: Decimal) -> bool:
    if not amount.is_finite() or shares < 0:
        return False
    if shares == 0:
        return amount == 0
    limit = fill_amount_in_yuan(plan.limit_price, shares)
    return amount > 0 and (amount <= limit if plan.side == "buy" else amount >= limit)


def _booked_points(reports: tuple[TerminalOrderEvidence, ...]) -> set[tuple[int, Decimal]]:
    quantity, amount = 0, Decimal(0)
    points = {(quantity, amount)}
    seen: set[str] = set()
    for report in reports:
        for fill in report.fills:
            if fill.fill_id in seen:
                continue
            seen.add(fill.fill_id)
            quantity += fill.shares
            amount += fill.amount
        points.add((quantity, amount))
    return points


def _validate_reported_amount_progression(
    plan: Plan,
    reports: tuple[TerminalOrderEvidence, ...],
    total_shares: int,
    total_amount: Decimal,
    final_shares: int,
) -> None:
    points = [point for report in reports if (point := report.reported_cumulative_point()) is not None]
    if total_shares == final_shares:
        points.append((total_shares, total_amount))
    verified = _booked_points(reports)
    previous_qty, previous_amount = 0, Decimal(0)
    for qty, gross in sorted(points):
        if qty == final_shares:
            _check(
                _amount_matches(plan, qty - total_shares, gross - total_amount),
                "去重逐笔与最终累计金额或限价不符",
            )
        _check(
            _amount_matches(plan, qty - previous_qty, gross - previous_amount)
            or (qty > previous_qty and (previous_qty, previous_amount) in verified and (qty, gross) in verified),
            "累计成交金额与其他凭证或完整明细不一致",
        )
        previous_qty, previous_amount = qty, gross


def validate_amounts(
    plan: Plan, evidence: TerminalOrderEvidence, history: tuple[TerminalOrderEvidence, ...] = ()
) -> None:
    """
    校验同一份凭证的累计及明细。部分明细之外的差额也须能按本单限价成交。
    """
    unique = {f.fill_id: f for f in evidence.fills}
    for f in evidence.fills:
        if f.occurred_at is not None:
            _check(
                f.occurred_at.utcoffset() is not None
                and f.occurred_at.astimezone(BEIJING).date() == f.trading_date
                and f.occurred_at <= evidence.observed_at,
                "成交时刻须带时区、属于北京交易日且不晚于观察时刻",
            )
        _check(
            f.shares > 0 and _amount_matches(plan, f.shares, f.amount),
            "成交数量、金额或限价不符",
        )
    quantity = sum(f.shares for f in unique.values())
    cumulative, amount = evidence.cumulative_shares, evidence.cumulative_amount
    _check(cumulative is None or quantity <= cumulative, "本份逐笔证据超过其累计数量")
    if amount is None:
        return
    _check(cumulative is not None and amount.is_finite(), "累计金额缺少有效累计股数或不是有限值")
    assert cumulative is not None
    balance = amount - sum((f.amount for f in unique.values()), Decimal(0))
    if _amount_matches(plan, cumulative - quantity, balance):
        return
    _check((cumulative, amount) in _booked_points((evidence, *history)), "逐笔成交与原单累计金额或限价不符")


def same_observation(previous: TerminalOrderEvidence, current: TerminalOrderEvidence) -> bool:
    """
    比较回报来源和业务事实；观察身份、时点及逐笔返回顺序不参与比较。
    """
    same_facts = (
        replace(current, evidence_id=previous.evidence_id, observed_at=previous.observed_at, fills=previous.fills)
        == previous
    )
    return same_facts and (current.fills == previous.fills or Counter(current.fills) == Counter(previous.fills))


def _plan_source_origin(tx: WriteTx, store: ExecutionStore, plan: Plan) -> tuple[str, tuple[str, ...]]:
    batch = store.find_batch(tx, plan.batch_id)
    if batch is None:
        return "", (plan.main_node_id,) if plan.main_node_id else ()
    intent_id_set = set(plan.intent_ids)
    node_ids = tuple(
        dict.fromkeys((plan.main_node_id, *(i.node_id for i in batch.intents if i.intent_id in intent_id_set)))
    )
    return batch.workflow_id, node_ids


def apply_evidence(
    tx: WriteTx,
    store: ExecutionStore,
    ledger: Ledger,
    order_id: str,
    e: TerminalOrderEvidence,
    now: datetime,
    key: str | None,
    *,
    refresh_observation: bool = False,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> Order:
    """
    在调用方事务内核对并保存证据。冲突拒绝整份输入；确切成交可先入账，终结另验。
    自动观察可刷新相邻同事实的记录，但不覆盖带请求身份的补录。

    :param tx: 调用方活动写事务句柄；成交、账本及余量释放均共享此事务。
    :param store: 执行域类型化存储接口。
    :param ledger: 资产账本接口。
    :param order_id: 本地原单稳定身份。
    :param e: 待核对的原单证据。
    :param now: 当前时间。
    :param key: 人工补录请求幂等键；自动观察时为空。
    :param refresh_observation: 是否允许刷新相邻同事实自动观察的观察时点。
    :return: 更新后的原单状态。
    """
    order = store.get_order(tx, order_id)
    if key is not None:
        replay = store.find_evidence_command(tx, order_id, key)
        if replay is not None:
            if replay != e:
                raise Rejected(Problem("blocked", "同一核对请求身份不能更换证据"))
            return order
        store.record_evidence_command(tx, order_id, key, e)
    previous = store.find_evidence(tx, e.evidence_id)
    if previous is not None:
        _check(previous == e and e.order_id == order_id, "证据身份已用于其他内容")
        if key is not None:
            store.mark_manual_evidence(tx, e.evidence_id)
        if notifications is not None:
            origin = store.get_order_origin(tx, order_id)
            plan, day = origin.plan, origin.trading_date
            wf_id, node_ids = _plan_source_origin(tx, store, plan)
            for f in e.fills:
                fill_ident = uuid5(NAMESPACE_URL, json.dumps([order_id, day.isoformat(), f.fill_id])).hex
                existing_fill = store.find_fill(tx, fill_ident)
                if existing_fill is not None:
                    notifications.append(
                        OrderFillNotification(
                            order_id=order_id,
                            plan=plan,
                            workflow_id=wf_id,
                            node_ids=node_ids,
                            fill=existing_fill,
                            is_first_fill=False,
                            cumulative_filled_shares=order.filled_shares,
                            cumulative_filled_amount=order.filled_amount,
                            event_time=e.observed_at,
                            duplicate=True,
                        )
                    )
            if order.reconciliation == "reconciled" and order.termination in (
                "filled",
                "remainder_cancelled",
                "rejected",
                "not_sent",
            ):
                notifications.append(
                    OrderTerminalNotification(
                        order=order,
                        plan=plan,
                        workflow_id=wf_id,
                        node_ids=node_ids,
                        event_time=e.observed_at,
                        duplicate=True,
                    )
                )
        return order
    origin = store.get_order_origin(tx, order_id)
    plan, day = origin.plan, origin.trading_date
    _check(
        e.order_id == order_id and bool(e.evidence_id.strip()) and bool(e.source_reference.strip()),
        "证据缺少稳定身份或来源",
    )
    _check(
        e.observed_at.utcoffset() is not None
        and e.trading_date == day
        and day <= e.observed_at.astimezone(BEIJING).date()
        and e.observed_at <= now,
        "证据日期不属于原单或观察时点无效",
    )
    ext = e.external_order_id
    _check(ext is None or (bool(ext.strip()) and ext == ext.strip()), "外部原单身份无效")
    _check(not ext or not order.external_order_id or ext == order.external_order_id, "证据与已绑定外部原单不符")
    _check(e.fact in ("unknown", "not_sent", "terminal_received") or ext is not None, "缺少可独立核对的外部原单身份")
    cumulative, cancelled = e.cumulative_shares, e.cancelled_shares
    _check(ext is not None or (not cumulative and not cancelled and not e.fills), "成交或撤余须提供明确的外部原单身份")
    _check(all(n is None or 0 <= n <= plan.shares for n in (cumulative, cancelled)), "证据累计数量越界")
    _check((cancelled or 0) + (cumulative or 0) <= plan.shares, "累计成交与撤余数量超过委托")
    _check(e.fact == "remainder_cancelled" or not cancelled, "非撤余证据不能确认已撤份额")
    _check(e.fact != "filled" or cumulative == plan.shares, "全部成交须有完整累计数量")
    _check(
        e.fact != "remainder_cancelled"
        or (cancelled is not None and cancelled > 0 and cumulative == plan.shares - cancelled),
        "撤余数量与委托数量不符",
    )
    _check(
        e.fact not in ("rejected", "not_sent") or (not e.fills and not cumulative and not cancelled),
        "未发或拒单与成交事实冲突",
    )
    history = store.list_evidence(tx, order_id=order_id)
    if refresh_observation and key is None and history and same_observation(history[-1], e):
        last = history[-1]
        if not store.is_manual_evidence(tx, last.evidence_id):
            if e.observed_at > last.observed_at:
                store.save_evidence(tx, replace(last, observed_at=e.observed_at))
            return order
    if ext:
        store.bind_origin_external_id(tx, order_id, ext)
    reports = (*history, e)
    endings = {
        (r.fact, r.cumulative_shares or 0, r.cancelled_shares or 0)
        for r in reports
        if r.fact in ("not_sent", "rejected", "filled", "remainder_cancelled")
    }
    _check(len(endings) <= 1, "同一原单有冲突的终结证据")
    terminal = next(iter(endings), None)
    known = max((r.cumulative_shares or 0 for r in reports), default=0)
    accepted = any(
        r.fact in ("accepted", "filled", "remainder_cancelled") or r.fills or r.cumulative_shares for r in reports
    )
    if terminal:
        _check(max(known, order.filled_shares) <= terminal[1], "已记账或报告的累计成交超过终结证据")
        _check(terminal[0] not in ("not_sent", "rejected") or not accepted, "已受理或成交的原单不能认定未发或拒绝")
        _check(
            terminal[0] != "not_sent" or not any(r.fact == "terminal_received" or r.external_order_id for r in reports),
            "已接收的原单不能认定未发送",
        )
    validate_amounts(plan, e, history)
    total, amount = order.filled_shares, order.filled_amount
    prior_filled_shares = order.filled_shares
    prior_reconciled = order.reconciliation == "reconciled"
    wf_id, node_ids = _plan_source_origin(tx, store, plan) if notifications is not None else ("", ())
    first_fill_emitted = prior_filled_shares > 0
    for f in e.fills:
        _check(
            bool(f.fill_id)
            and f.fill_id == f.fill_id.strip()
            and f.order_id == order_id
            and ext is not None
            and f.external_order_id == ext
            and f.trading_date == day,
            "成交身份、原单归属或交易日不符",
        )
        identity = uuid5(NAMESPACE_URL, json.dumps([order_id, day.isoformat(), f.fill_id])).hex
        booked = BookedFill(
            identity, order_id, f.external_order_id, day, f.shares, f.amount, f.fill_id, occurred_at=f.occurred_at
        )
        old = store.find_fill(tx, identity)
        if old is not None:
            _check(
                old == replace(booked, occurred_at=old.occurred_at)
                and (old.occurred_at is None or booked.occurred_at is None or old.occurred_at == booked.occurred_at),
                "同一成交身份内容不一致",
            )
            if old.occurred_at is None and booked.occurred_at is not None:
                store.save_fill(tx, booked)
                old = booked
            if notifications is not None:
                notifications.append(
                    OrderFillNotification(
                        order_id=order_id,
                        plan=plan,
                        workflow_id=wf_id,
                        node_ids=node_ids,
                        fill=old,
                        is_first_fill=False,
                        cumulative_filled_shares=total,
                        cumulative_filled_amount=amount,
                        event_time=e.observed_at,
                        duplicate=True,
                    )
                )
            continue
        total += f.shares
        _check(total <= plan.shares and (not terminal or total <= terminal[1]), "逐笔成交超过原单或已确认终结数量")
        store.save_fill(tx, booked)
        ledger.apply_fill(tx, plan, booked, total - f.shares, amount)
        amount += f.amount
        if notifications is not None:
            is_first = not first_fill_emitted
            first_fill_emitted = True
            notifications.append(
                OrderFillNotification(
                    order_id=order_id,
                    plan=plan,
                    workflow_id=wf_id,
                    node_ids=node_ids,
                    fill=booked,
                    is_first_fill=is_first,
                    cumulative_filled_shares=total,
                    cumulative_filled_amount=amount,
                    event_time=e.observed_at,
                    duplicate=False,
                )
            )
    final_shares = terminal[1] if terminal else plan.shares
    _validate_reported_amount_progression(plan, reports, total, amount, final_shares)
    result = replace(
        order,
        external_order_id=ext or order.external_order_id,
        filled_shares=total,
        filled_amount=amount,
        calculated_fee=(
            ledger.cumulative_fee(plan.fee_rule, plan.side, amount, plan.position.security)
            if total
            else order.calculated_fee
        ),
    )
    if accepted or total:
        result = replace(result, send_state="terminal_received", acceptance="accepted", termination="open")
    elif e.fact == "terminal_received":
        result = replace(result, send_state="terminal_received")
    if terminal:
        fact, expected, _ = terminal
        if fact == "not_sent":
            result = replace(result, send_state="not_sent", termination="not_sent")
        elif fact == "rejected":
            result = replace(result, send_state="terminal_received", acceptance="rejected", termination="rejected")
        elif fact == "filled":
            result = replace(result, termination="filled")
        elif fact == "remainder_cancelled":
            result = replace(result, termination="remainder_cancelled", cancel_state="confirmed")
        complete = total == expected
    else:
        complete = total == plan.shares
        if complete:
            result = replace(result, termination="filled")
    if complete:
        if order.reconciliation != "reconciled":
            ledger.release_remainder(tx, order_id)
        result = replace(result, reconciliation="reconciled")
    else:
        result = replace(
            result, reconciliation="needs_evidence" if terminal or total < known or e.fact == "unknown" else "tracking"
        )
    store.save_evidence(tx, e)
    if key is not None:
        store.mark_manual_evidence(tx, e.evidence_id)
    store.save_order(tx, result)
    if complete:
        if notifications is not None:
            notifications.append(
                OrderTerminalNotification(
                    order=result,
                    plan=plan,
                    workflow_id=wf_id,
                    node_ids=node_ids,
                    event_time=e.observed_at,
                    duplicate=prior_reconciled,
                )
            )
        store.prune_commands(tx, now.astimezone(BEIJING).date(), exclude_order_id=order_id)
    return result


__all__ = [
    "apply_evidence",
    "same_observation",
    "validate_amounts",
]
