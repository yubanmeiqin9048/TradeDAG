"""
模拟委托的连续竞价五档撮合：在调用方短写事务内完成逐档成交、单元内去重、累计费用核算与撮合依据持久化。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid4, uuid5

from contracts.data import MarketData, MarketDemand, MarketUpdate
from contracts.execution import BookedFill, Order, SimulatedMatch, SimulatedMatchLevel
from contracts.ledger import Ledger
from contracts.runtime import ReadTx, WriteTx
from storage.execution import ExecutionStore, OrderOrigin, SimBookSide, SimulatedBaseline

from .rules import BEIJING, is_continuous_trading

INITIAL_WAITING_REASON = "等待生效后的新有效行情"
_ZERO = Decimal(0)


def continuous_demands(
    tx: ReadTx,
    store: ExecutionStore,
    ledger: Ledger,
    market: MarketData,
    now: datetime,
) -> tuple[MarketDemand, ...]:
    """
    返回当前连续竞价时段内所有活动模拟委托对应的行情采集需求；非交易日、休市或无开放委托时返回空元组。

    :param tx: 调用方活动只读或写事务句柄。
    :param store: 执行域类型化存储接口。
    :param ledger: 资产账本接口，用于校验单元及模拟周期仍处于活动状态。
    :param market: 行情与交易日历接口。
    :param now: 当前调度时刻。
    :return: 待统一采集的连续竞价行情需求元组。
    """
    local = now.astimezone(BEIJING)
    if market.trading_day(local.date()) != "open" or not is_continuous_trading(now):
        return ()
    origins = store.list_open_simulated_origins(tx, trading_date=local.date())
    if not origins:
        return ()
    units = {u.unit_id: u for u in ledger.units(tx, tuple({o.plan.position.unit_id for o in origins}))}
    demands: list[MarketDemand] = []
    for origin in origins:
        unit = units.get(origin.plan.position.unit_id)
        effective_at = origin.order.effective_at
        if (
            unit is None
            or unit.archived
            or unit.environment != "simulated"
            or unit.cycle_id != origin.plan.cycle_id
            or effective_at is None
        ):
            continue
        demands.append(MarketDemand(origin.plan.position.security, effective_at))
    return tuple(demands)


def _is_after_baseline(update: MarketUpdate, baseline: SimulatedBaseline | None) -> bool:
    if baseline is None:
        return True
    stamp = update.stamp
    if stamp is None:
        return False
    if stamp.sequence is not None and baseline.sequence is not None:
        if stamp.sequence > baseline.sequence:
            return True
        if stamp.sequence <= baseline.sequence:
            return False
    if stamp.source_time is not None and baseline.source_time is not None:
        if stamp.source_time > baseline.source_time:
            return True
        if stamp.source_time <= baseline.source_time:
            return False
    return (update.bids, update.asks) != (baseline.bids, baseline.asks)


def _record_non_fill_match(
    tx: WriteTx,
    store: ExecutionStore,
    order: Order,
    remaining: int,
    update: MarketUpdate,
    effective_at: datetime,
    reason: str,
    *,
    match_id: str | None = None,
) -> None:
    stamp = update.stamp
    existing = store.list_sim_matches(tx, order_id=order.order_id)
    if match_id is None and existing:
        last = existing[-1]
        if (
            last.mode == "continuous"
            and last.outcome == "waiting"
            and last.update_id == update.update_id
            and last.waiting_reason == reason
            and last.remaining_shares == remaining
        ):
            if update.observed_at > last.observed_at:
                store.save_sim_match(
                    tx,
                    replace(
                        last,
                        observed_at=update.observed_at,
                        quote_received_at=stamp.received_at if stamp else None,
                        quote_source_time=stamp.source_time if stamp else None,
                        quote_sequence=stamp.sequence if stamp else None,
                    ),
                )
            return
    store.save_sim_match(
        tx,
        SimulatedMatch(
            match_id=match_id or uuid4().hex,
            order_id=order.order_id,
            mode="continuous",
            outcome="waiting",
            update_id=update.update_id,
            effective_at=effective_at,
            observed_at=update.observed_at,
            quote_received_at=stamp.received_at if stamp else None,
            quote_source_time=stamp.source_time if stamp else None,
            quote_sequence=stamp.sequence if stamp else None,
            levels=(),
            filled_shares=0,
            filled_amount=_ZERO,
            fee_delta=_ZERO,
            cumulative_filled_shares=order.filled_shares,
            remaining_shares=remaining,
            waiting_reason=reason,
        ),
    )


def _match_order(
    tx: WriteTx,
    store: ExecutionStore,
    ledger: Ledger,
    origin: OrderOrigin,
    update: MarketUpdate,
) -> Order:
    order = origin.order
    plan = origin.plan
    effective_at = order.effective_at
    assert effective_at is not None and plan.cycle_id is not None
    remaining = plan.shares - order.filled_shares
    if remaining <= 0:
        return order

    if update.status == "duplicate":
        return order

    if update.status == "unavailable":
        reason = update.problem.message if update.problem else "行情不可用，继续等待有效盘口"
        _record_non_fill_match(tx, store, order, remaining, update, effective_at, reason)
        if order.waiting_reason != reason:
            updated = replace(order, waiting_reason=reason)
            store.save_order(tx, updated)
            return updated
        return order

    stamp = update.stamp
    if update.update_id is None or stamp is None or stamp.trading_date != origin.trading_date:
        return order

    if not update.eligible_after(effective_at):
        reason = "行情时间未晚于委托生效时刻，继续等待新行情"
        if order.filled_shares == 0:
            _record_non_fill_match(tx, store, order, remaining, update, effective_at, reason)
            if order.waiting_reason != reason:
                updated = replace(order, waiting_reason=reason)
                store.save_order(tx, updated)
                return updated
        return order

    baseline = store.find_sim_baseline(tx, order.order_id)
    if not _is_after_baseline(update, baseline):
        return order

    match_id = uuid5(NAMESPACE_URL, json.dumps(["sim_match", order.order_id, update.update_id])).hex
    if store.find_sim_match(tx, match_id) is not None:
        return order

    book_side: SimBookSide = "ask" if plan.side == "buy" else "bid"
    side_levels = tuple(sorted(update.asks if plan.side == "buy" else update.bids, key=lambda lv: lv.rank))
    unit_id = plan.position.unit_id
    cycle_id = plan.cycle_id

    matched_levels: list[SimulatedMatchLevel] = []
    previous_shares = order.filled_shares
    previous_amount = order.filled_amount
    previous_fee = order.calculated_fee
    had_price_eligible = False
    exhausted_by_unit = False

    for level in side_levels:
        if plan.side == "buy" and level.price > plan.limit_price:
            break
        if plan.side == "sell" and level.price < plan.limit_price:
            break
        visible = int(level.shares)
        if visible <= 0:
            continue
        had_price_eligible = True
        consumed = store.get_sim_consumption(tx, unit_id, cycle_id, update.update_id, book_side, level.rank)
        available = visible - consumed
        if available <= 0:
            exhausted_by_unit = True
            continue
        fill_shares = min(remaining, available)
        if fill_shares <= 0:
            break
        fill_amount = level.price * fill_shares
        fill_id = uuid5(NAMESPACE_URL, json.dumps(["sim_fill", order.order_id, update.update_id, level.rank])).hex
        if store.find_fill(tx, fill_id) is not None:
            continue
        booked = BookedFill(
            fill_id=fill_id,
            order_id=order.order_id,
            external_order_id="",
            trading_date=origin.trading_date,
            shares=fill_shares,
            amount=fill_amount,
            broker_fill_id="",
        )
        store.save_fill(tx, booked)
        ledger.apply_fill(tx, plan, booked, previous_shares, previous_amount)
        store.add_sim_consumption(tx, unit_id, cycle_id, update.update_id, book_side, level.rank, fill_shares)
        previous_shares += fill_shares
        previous_amount += fill_amount
        remaining -= fill_shares
        matched_levels.append(
            SimulatedMatchLevel(
                rank=level.rank,
                price=level.price,
                visible_shares=visible,
                available_shares=available,
                filled_shares=fill_shares,
                amount=fill_amount,
                fill_id=fill_id,
            )
        )
        if remaining == 0:
            break

    delta_shares = previous_shares - order.filled_shares
    delta_amount = previous_amount - order.filled_amount
    new_fee = ledger.cumulative_fee(plan.fee_rule, plan.side, previous_amount) if previous_shares else _ZERO
    fee_delta = new_fee - previous_fee

    if delta_shares == 0:
        if not side_levels:
            reason = "卖盘无可见对手盘，继续挂单等待" if plan.side == "buy" else "买盘无可见对手盘，继续挂单等待"
        elif exhausted_by_unit:
            reason = "同单元已消耗本次行情可用对手盘量，余量继续等待"
        elif not had_price_eligible:
            reason = (
                "卖盘价格高于委托限价，无符合限价的对手盘，继续挂单等待"
                if plan.side == "buy"
                else "买盘价格低于委托限价，无符合限价的对手盘，继续挂单等待"
            )
        else:
            reason = "对手盘可见股数为零，继续挂单等待"
        _record_non_fill_match(tx, store, order, remaining, update, effective_at, reason, match_id=match_id)
        if order.waiting_reason != reason:
            updated = replace(order, waiting_reason=reason)
            store.save_order(tx, updated)
            return updated
        return order

    if remaining == 0:
        outcome = "filled"
        waiting_reason = None
        updated = replace(
            order,
            filled_shares=previous_shares,
            filled_amount=previous_amount,
            calculated_fee=new_fee,
            remaining_shares=0,
            termination="filled",
            reconciliation="reconciled",
            waiting_reason=None,
        )
    else:
        outcome = "partial"
        waiting_reason = f"部分成交，余量 {remaining} 股等待新的有效对手盘"
        updated = replace(
            order,
            filled_shares=previous_shares,
            filled_amount=previous_amount,
            calculated_fee=new_fee,
            remaining_shares=remaining,
            waiting_reason=waiting_reason,
        )

    store.save_sim_match(
        tx,
        SimulatedMatch(
            match_id=match_id,
            order_id=order.order_id,
            mode="continuous",
            outcome=outcome,
            update_id=update.update_id,
            effective_at=effective_at,
            observed_at=update.observed_at,
            quote_received_at=stamp.received_at,
            quote_source_time=stamp.source_time,
            quote_sequence=stamp.sequence,
            levels=tuple(matched_levels),
            filled_shares=delta_shares,
            filled_amount=delta_amount,
            fee_delta=fee_delta,
            cumulative_filled_shares=previous_shares,
            remaining_shares=remaining,
            waiting_reason=waiting_reason,
        ),
    )
    store.save_order(tx, updated)
    return updated


def consume_continuous_update(
    tx: WriteTx,
    store: ExecutionStore,
    ledger: Ledger,
    market: MarketData,
    update: MarketUpdate,
) -> tuple[Order, ...]:
    """
    在统一行情调度的短写事务内消费一次连续竞价行情更新，按虚拟单元隔离并原子更新所有相关模拟委托。

    :param tx: 行情调度持有的活动写事务句柄；成交、消耗、账本与游标共同提交或回滚。
    :param store: 执行域类型化存储接口。
    :param ledger: 资产账本接口。
    :param market: 行情与交易日历接口。
    :param update: 宿主判断后的市场行情更新事件。
    :return: 本次处理后的相关模拟原单元组。
    """
    if update.session is not None:
        return ()
    local = update.observed_at.astimezone(BEIJING)
    if market.trading_day(local.date()) != "open" or not is_continuous_trading(update.observed_at):
        return ()
    origins = store.list_open_simulated_origins(tx, security=update.security, trading_date=local.date())
    if not origins:
        return ()
    units = {u.unit_id: u for u in ledger.units(tx, tuple({o.plan.position.unit_id for o in origins}))}
    results: list[Order] = []
    for origin in origins:
        unit = units.get(origin.plan.position.unit_id)
        if (
            unit is None
            or unit.archived
            or unit.environment != "simulated"
            or unit.cycle_id != origin.plan.cycle_id
            or origin.order.effective_at is None
            or origin.plan.cycle_id is None
        ):
            continue
        results.append(_match_order(tx, store, ledger, origin, update))
    return tuple(results)
