"""
同一原单的证据合并：区分已报告累计与逐笔可记账事实，迟到明细补足前不释放余量。
"""

from dataclasses import replace
from datetime import date, datetime
from sqlite3 import Connection, IntegrityError

from contracts.workbench.common import Problem, Rejected
from contracts.workbench.execution import Order, OrderEvidence
from contracts.workbench.ledger import Ledger

from .rules import BEIJING
from .store import EVIDENCE, FILLS, ORDERS, PLANS


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise Rejected(Problem("invalid", message))


def apply_evidence(
    tx: Connection, ledger: Ledger, order_id: str, e: OrderEvidence, now: datetime, key: str | None
) -> Order:
    """
    在调用方事务内核对并保存证据。冲突拒绝整份输入；确切成交可先入账，终结另验。
    """
    order = ORDERS.get(tx, order_id)
    if key is not None:
        body = EVIDENCE.adapter.dump_json(e).decode()
        replay = tx.execute(
            "SELECT body FROM ex_command WHERE action='evidence' AND target=? AND key=?", (order_id, key)
        ).fetchone()
        if replay:
            if replay[0] != body:
                raise Rejected(Problem("blocked", "同一核对请求身份不能更换证据"))
            return order
        tx.execute("INSERT INTO ex_command VALUES ('evidence',?,?,?)", (order_id, key, body))
    previous = EVIDENCE.find(tx, e.evidence_id)
    if previous:
        _check(previous == e and e.order_id == order_id, "证据身份已用于其他内容")
        return order
    plan = PLANS.get(tx, order.plan_id)
    day = date.fromisoformat(tx.execute("SELECT day FROM ex_origin WHERE id=?", (order_id,)).fetchone()[0])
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
    _check(ext is None or bool(ext.strip()) and ext == ext.strip(), "外部原单身份无效")
    _check(not ext or not order.external_order_id or ext == order.external_order_id, "证据与已绑定外部原单不符")
    if ext:
        try:
            tx.execute("UPDATE ex_origin SET external_id=? WHERE id=?", (ext, order_id))
        except IntegrityError as exc:
            raise Rejected(Problem("invalid", "外部原单已绑定到另一张本地原单")) from exc
    _check(e.fact in ("unknown", "not_sent", "terminal_received") or ext is not None, "缺少可独立核对的外部原单身份")
    cumulative, cancelled = e.cumulative_shares, e.cancelled_shares
    _check(ext is not None or not cumulative and not cancelled and not e.fills, "成交或撤余须提供明确的外部原单身份")
    _check(
        all(n is None or type(n) is int and 0 <= n <= plan.shares for n in (cumulative, cancelled)), "证据累计数量越界"
    )
    _check((cancelled or 0) + (cumulative or 0) <= plan.shares, "累计成交与撤余数量超过委托")
    _check(e.fact == "remainder_cancelled" or not cancelled, "非撤余证据不能确认已撤份额")
    _check(e.fact != "filled" or cumulative == plan.shares, "全部成交须有完整累计数量")
    _check(
        e.fact != "remainder_cancelled"
        or (cancelled is not None and cancelled > 0 and cumulative == plan.shares - cancelled),
        "撤余数量与委托数量不符",
    )
    _check(
        e.fact not in ("rejected", "not_sent") or not e.fills and not cumulative and not cancelled,
        "未发或拒单与成交事实冲突",
    )
    history = EVIDENCE.select(tx, order_id=order_id)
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
    total, amount = order.filled_shares, order.filled_amount
    for f in e.fills:
        _check(
            bool(f.fill_id.strip())
            and f.order_id == order_id
            and ext is not None
            and f.external_order_id == ext
            and f.trading_date == day,
            "成交身份、原单归属或交易日不符",
        )
        _check(type(f.shares) is int and f.shares > 0 and f.amount.is_finite() and f.amount > 0, "成交数量或金额无效")
        limit = plan.limit_price * f.shares
        _check((f.amount <= limit if plan.side == "buy" else f.amount >= limit), "成交金额超出原单限价")
        old = FILLS.find(tx, f.fill_id)
        if old:
            _check(old == f, "同一成交身份内容不一致")
            continue
        total += f.shares
        _check(total <= plan.shares and (not terminal or total <= terminal[1]), "逐笔成交超过原单或已确认终结数量")
        FILLS.put(tx, f.fill_id, f)
        ledger.apply_fill(tx, plan, f, amount)
        amount += f.amount
    if e.fills and cumulative is not None:
        unique = {f.fill_id: f.shares for f in e.fills}
        _check(sum(unique.values()) <= cumulative, "本份逐笔证据超过其累计数量")
    result = replace(
        order,
        external_order_id=ext or order.external_order_id,
        filled_shares=total,
        filled_amount=amount,
        calculated_fee=ledger.cumulative_fee(plan.fee_rule, plan.side, amount) if total else order.calculated_fee,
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
    EVIDENCE.put(tx, e.evidence_id, e)
    ORDERS.put(tx, order_id, result)
    return result
