from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from tradedag.trading.models import OrderEventFacts, OrderFillNotification, OrderLifecycleNotification

from .models import EntryEvent, OrderEventSchedule, TriggerNode


def _matches_scope(workflow_id: str, schedule: OrderEventSchedule, note: OrderLifecycleNotification) -> bool:
    if schedule.side is not None and schedule.side != note.plan.side:
        return False
    if schedule.scope == "current_workflow":
        if workflow_id != note.workflow_id:
            return False
        if schedule.node_ids and not any(node_id in schedule.node_ids for node_id in note.node_ids):
            return False
        if not schedule.unit_ids:
            return True
    return note.plan.position.unit_id in schedule.unit_ids


def order_entry_event(
    note: OrderLifecycleNotification,
    *,
    workflow_id: str,
    entry_id: str,
    trigger: TriggerNode,
    received_at: datetime,
    fill_price: Decimal | None = None,
) -> EntryEvent | None:
    """
    按入口范围和委托状态生成带稳定身份的事件。保留原始事实时刻和接收时刻，重复首次成交通知仅供接收方核对去重。
    """
    schedule = trigger.schedule
    if not isinstance(schedule, OrderEventSchedule) or not _matches_scope(workflow_id, schedule, note):
        return None
    kind = schedule.event_kind
    plan = note.plan
    if isinstance(note, OrderFillNotification):
        order_id = note.order_id
        if kind == "each_fill":
            event_id = f"order:each_fill:{order_id}:{note.fill.fill_id}"
            chain_id = f"order:{order_id}:fill:{note.fill.fill_id}"
        elif kind == "first_fill" and (note.is_first_fill or note.duplicate):
            event_id = f"order:first_fill:{order_id}"
            chain_id = f"order:{order_id}:first_fill"
        else:
            return None
        shares = note.cumulative_filled_shares
        amount = note.cumulative_filled_amount
        fill = note.fill
        if fill_price is None:
            fill_price = fill.amount / Decimal(fill.shares)
        termination = None
    else:
        order = note.order
        termination = order.termination
        terminal_kind = {
            "filled": "all_filled",
            "remainder_cancelled": "cancelled_remainder",
            "rejected": "rejected_or_unsent",
            "not_sent": "rejected_or_unsent",
        }.get(termination)
        if order.reconciliation != "reconciled" or terminal_kind is None or kind not in ("any_terminal", terminal_kind):
            return None
        order_id = order.order_id
        event_id = f"order:{kind}:{order_id}"
        chain_id = f"order:{order_id}:terminal:{kind}"
        shares = order.filled_shares
        amount = order.filled_amount
        fill = None

    facts = OrderEventFacts(
        event_kind=kind,
        order_id=order_id,
        plan_id=plan.plan_id,
        source_workflow_id=note.workflow_id,
        source_node_id=plan.main_node_id,
        source_node_ids=note.node_ids,
        unit_id=plan.position.unit_id,
        environment=plan.environment,
        side=plan.side,
        security=plan.position.security,
        event_time=note.event_time,
        termination=termination,
        fill_id=fill.fill_id if fill else None,
        fill_price=fill_price if fill else None,
        fill_shares=fill.shares if fill else None,
        fill_amount=fill.amount if fill else None,
        cumulative_filled_shares=shares,
        cumulative_filled_amount=amount,
        average_fill_price=amount / Decimal(shares) if shares else None,
    )
    return EntryEvent(
        event_id=event_id,
        workflow_id=workflow_id,
        entry_id=entry_id,
        event_type="order_event",
        status="queued",
        chain_id=chain_id,
        chain_path=(f"order:{order_id}",),
        event_time=note.event_time,
        created_at=received_at,
        expires_at=note.event_time + timedelta(seconds=trigger.run_seconds),
        updated_at=received_at,
        securities=(plan.position.security,),
        order_event=facts,
    )
