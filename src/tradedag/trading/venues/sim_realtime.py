"""
实时模拟撮合场所：在调用方短写事务内完成连续竞价五档撮合、开收盘集合竞价撮合、
单元内去重、累计费用核算、撮合依据持久化与日终/重启恢复。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from tradedag_sdk.data import AuctionSession, BookLevel
from tradedag_sdk.types import BEIJING, Security

from tradedag.kernel.rules import (
    auction_at,
    auction_collect_at,
    continuous_session_start,
    fill_amount_in_yuan,
    is_continuous_trading,
)
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.market.models import MarketData, MarketDemand, MarketUpdate
from tradedag.trading.models import (
    Batch,
    BookedFill,
    Ledger,
    Order,
    OrderFillNotification,
    OrderLifecycleNotification,
    OrderOrigin,
    OrderTerminalNotification,
    Plan,
    SimulatedMatch,
    SimulatedMatchLevel,
)

INITIAL_WAITING_REASON = "等待生效后的新有效行情"
_ZERO = Decimal(0)
type AuctionMode = Literal["open_auction", "close_auction"]
type SimBookSide = Literal["ask", "bid", "auction"]


@dataclass(frozen=True)
class SimulatedBaseline:
    """
    模拟委托生效瞬间采集的五档盘口基线，用于过滤生效前的陈旧盘口快照。
    """

    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    sequence: int | None
    source_time: datetime | None


class SimMatchingStore(Protocol):
    """
    实时模拟撮合所需的执行存储最小协议，使场所层不直接依赖执行域私有 SQL 实现。
    """

    def list_open_simulated_origins(
        self,
        tx: ReadTx,
        *,
        security: Security | None = None,
        trading_date: date | None = None,
    ) -> tuple[OrderOrigin, ...]: ...

    def find_sim_match(self, tx: ReadTx, match_id: str) -> SimulatedMatch | None: ...

    def list_sim_matches(self, tx: ReadTx, *, order_id: str) -> tuple[SimulatedMatch, ...]: ...

    def save_sim_match(self, tx: WriteTx, match: SimulatedMatch) -> None: ...

    def find_sim_baseline(self, tx: ReadTx, order_id: str) -> SimulatedBaseline | None: ...

    def clear_sim_baseline(self, tx: WriteTx, order_id: str) -> None: ...

    def get_sim_consumption(
        self,
        tx: ReadTx,
        unit_id: str,
        cycle_id: str,
        update_id: str,
        side: SimBookSide,
        rank: int,
    ) -> int: ...

    def add_sim_consumption(
        self,
        tx: WriteTx,
        unit_id: str,
        cycle_id: str,
        update_id: str,
        side: SimBookSide,
        rank: int,
        shares: int,
    ) -> int: ...

    def find_fill(self, tx: ReadTx, fill_id: str) -> BookedFill | None: ...

    def save_fill(self, tx: WriteTx, fill: BookedFill) -> None: ...

    def save_order(self, tx: WriteTx, order: Order) -> None: ...

    def find_batch(self, tx: ReadTx, batch_id: str) -> Batch | None: ...


def auction_match_id(order_id: str, mode: AuctionMode, trading_date: date) -> str:
    """
    按原单、竞价场次与北京交易日生成确定性撮合依据身份，确保同场至多撮合或跳过一次。
    """
    return uuid5(NAMESPACE_URL, json.dumps(["sim_match", order_id, mode, trading_date.isoformat()])).hex


def _active_simulated_origins(
    tx: ReadTx,
    store: SimMatchingStore,
    ledger: Ledger,
    *,
    security: Security | None = None,
    trading_date: date | None = None,
) -> tuple[OrderOrigin, ...]:
    origins = store.list_open_simulated_origins(tx, security=security, trading_date=trading_date)
    if not origins:
        return ()
    units = {u.unit_id: u for u in ledger.units(tx, tuple({o.plan.position.unit_id for o in origins}))}
    result: list[OrderOrigin] = []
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
        result.append(origin)
    return tuple(result)


def _continuous_demands(origins: tuple[OrderOrigin, ...]) -> tuple[MarketDemand, ...]:
    return tuple(
        MarketDemand(origin.plan.position.security, origin.order.effective_at)
        for origin in origins
        if origin.order.effective_at is not None
    )


def matching_demands(
    tx: ReadTx,
    store: SimMatchingStore,
    ledger: Ledger,
    market: MarketData,
    now: datetime,
) -> tuple[MarketDemand, ...]:
    """
    按北京时间交易日历与时段汇总当前活动模拟委托的集合竞价与连续竞价行情需求；
    非交易日、休市或无开放委托时返回空元组，不产生额外采集。

    :param tx: 调用方活动只读或写事务句柄。
    :param store: 执行域模拟撮合存储协议。
    :param ledger: 资产账本接口，用于校验单元及模拟周期仍处于活动状态。
    :param market: 行情与交易日历接口。
    :param now: 当前调度时刻。
    :return: 按竞价优先、连续竞价其次排列的行情需求元组。
    """
    local = now.astimezone(BEIJING)
    today = local.date()
    if market.trading_day(today) != "open":
        return ()
    origins = _active_simulated_origins(tx, store, ledger, trading_date=today)
    if not origins:
        return ()
    open_at = auction_at(today, "open")
    close_at = auction_at(today, "close")
    demands: list[MarketDemand] = []
    if local >= auction_collect_at(today, "open"):
        for origin in origins:
            effective_at = origin.order.effective_at
            assert effective_at is not None
            if (
                effective_at < open_at
                and store.find_sim_match(tx, auction_match_id(origin.order.order_id, "open_auction", today)) is None
            ):
                demands.append(MarketDemand(origin.plan.position.security, effective_at, "open"))
    if local >= auction_collect_at(today, "close"):
        for origin in origins:
            effective_at = origin.order.effective_at
            assert effective_at is not None
            if (
                effective_at < close_at
                and store.find_sim_match(tx, auction_match_id(origin.order.order_id, "close_auction", today)) is None
            ):
                demands.append(MarketDemand(origin.plan.position.security, effective_at, "close"))
    if is_continuous_trading(now):
        demands.extend(_continuous_demands(origins))
    return tuple(demands)


def continuous_demands(
    tx: ReadTx,
    store: SimMatchingStore,
    ledger: Ledger,
    market: MarketData,
    now: datetime,
) -> tuple[MarketDemand, ...]:
    """
    返回当前连续竞价时段内所有活动模拟委托对应的行情采集需求；非交易日、休市或无开放委托时返回空元组。

    :param tx: 调用方活动只读或写事务句柄。
    :param store: 执行域模拟撮合存储协议。
    :param ledger: 资产账本接口，用于校验单元及模拟周期仍处于活动状态。
    :param market: 行情与交易日历接口。
    :param now: 当前调度时刻。
    :return: 待统一采集的连续竞价行情需求元组。
    """
    local = now.astimezone(BEIJING)
    if market.trading_day(local.date()) != "open" or not is_continuous_trading(now):
        return ()
    return _continuous_demands(_active_simulated_origins(tx, store, ledger, trading_date=local.date()))


def _is_after_baseline(update: MarketUpdate, baseline: SimulatedBaseline | None) -> bool:
    if baseline is None:
        return True
    stamp = update.stamp
    if stamp is None:
        return False
    if stamp.sequence is not None and baseline.sequence is not None:
        return stamp.sequence > baseline.sequence
    if stamp.source_time is not None and baseline.source_time is not None:
        return stamp.source_time > baseline.source_time
    return (update.bids, update.asks) != (baseline.bids, baseline.asks)


def _record_non_fill_match(
    tx: WriteTx,
    store: SimMatchingStore,
    order: Order,
    remaining: int,
    update: MarketUpdate,
    effective_at: datetime,
    reason: str,
) -> None:
    stamp = update.stamp
    next_received_at = stamp.received_at if stamp else None
    next_source_time = stamp.source_time if stamp else None
    next_sequence = stamp.sequence if stamp else None
    existing = store.list_sim_matches(tx, order_id=order.order_id)
    if existing:
        last = existing[-1]
        if (
            last.mode == "continuous"
            and last.outcome == "waiting"
            and last.waiting_reason == reason
            and last.remaining_shares == remaining
            and last.cumulative_filled_shares == order.filled_shares
        ):
            if update.observed_at > last.observed_at or (
                update.observed_at == last.observed_at
                and (
                    last.update_id != update.update_id
                    or last.quote_received_at != next_received_at
                    or last.quote_source_time != next_source_time
                    or last.quote_sequence != next_sequence
                )
            ):
                store.save_sim_match(
                    tx,
                    replace(
                        last,
                        update_id=update.update_id,
                        observed_at=update.observed_at,
                        quote_received_at=next_received_at,
                        quote_source_time=next_source_time,
                        quote_sequence=next_sequence,
                    ),
                )
            return
    store.save_sim_match(
        tx,
        SimulatedMatch(
            match_id=uuid4().hex,
            order_id=order.order_id,
            mode="continuous",
            outcome="waiting",
            update_id=update.update_id,
            effective_at=effective_at,
            observed_at=update.observed_at,
            quote_received_at=next_received_at,
            quote_source_time=next_source_time,
            quote_sequence=next_sequence,
            levels=(),
            filled_shares=0,
            filled_amount=_ZERO,
            fee_delta=_ZERO,
            cumulative_filled_shares=order.filled_shares,
            remaining_shares=remaining,
            waiting_reason=reason,
        ),
    )


def _sim_plan_source_origin(tx: WriteTx, store: SimMatchingStore, plan: Plan) -> tuple[str, tuple[str, ...]]:
    batch = store.find_batch(tx, plan.batch_id)
    if batch is None:
        return "", (plan.main_node_id,) if plan.main_node_id else ()
    intent_id_set = set(plan.intent_ids)
    node_ids = tuple(
        dict.fromkeys((plan.main_node_id, *(i.node_id for i in batch.intents if i.intent_id in intent_id_set)))
    )
    return batch.workflow_id, node_ids


def _match_order(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    origin: OrderOrigin,
    update: MarketUpdate,
    *,
    notifications: list[OrderLifecycleNotification] | None = None,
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

    if baseline is not None:
        store.clear_sim_baseline(tx, order.order_id)

    book_side: SimBookSide = "ask" if plan.side == "buy" else "bid"
    side_levels = tuple(sorted(update.asks if plan.side == "buy" else update.bids, key=lambda lv: lv.rank))
    unit_id = plan.position.unit_id
    cycle_id = plan.cycle_id

    matched_levels: list[SimulatedMatchLevel] = []
    booked_fills: list[tuple[BookedFill, bool, int, Decimal]] = []
    previous_shares = order.filled_shares
    previous_amount = order.filled_amount
    previous_fee = order.calculated_fee
    first_fill_emitted = previous_shares > 0
    had_price_eligible = False
    exhausted_by_unit = False

    for level in side_levels:
        if plan.side == "buy" and level.price > plan.limit_price:
            break
        if plan.side == "sell" and level.price < plan.limit_price:
            break
        had_price_eligible = True
        visible = int(level.shares)
        if visible <= 0:
            continue
        consumed = store.get_sim_consumption(tx, unit_id, cycle_id, update.update_id, book_side, level.rank)
        available = visible - consumed
        if available <= 0:
            exhausted_by_unit = True
            continue
        fill_shares = min(remaining, available)
        if fill_shares <= 0:
            break
        fill_amount = fill_amount_in_yuan(level.price, fill_shares)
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
        is_first = not first_fill_emitted
        first_fill_emitted = True
        booked_fills.append((booked, is_first, previous_shares, previous_amount))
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
    new_fee = (
        ledger.cumulative_fee(plan.fee_rule, plan.side, previous_amount, plan.position.security)
        if previous_shares
        else _ZERO
    )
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
        _record_non_fill_match(tx, store, order, remaining, update, effective_at, reason)
        if order.waiting_reason != reason:
            updated = replace(order, waiting_reason=reason)
            store.save_order(tx, updated)
            return updated
        return order

    if remaining == 0:
        outcome: Literal["filled", "partial"] = "filled"
        waiting_reason: str | None = None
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
    if notifications is not None:
        wf_id, node_ids = _sim_plan_source_origin(tx, store, plan)
        for booked, is_first, cum_s, cum_a in booked_fills:
            notifications.append(
                OrderFillNotification(
                    order_id=order.order_id,
                    plan=plan,
                    workflow_id=wf_id,
                    node_ids=node_ids,
                    fill=booked,
                    is_first_fill=is_first,
                    cumulative_filled_shares=cum_s,
                    cumulative_filled_amount=cum_a,
                    event_time=update.observed_at,
                )
            )
        if updated.reconciliation == "reconciled":
            notifications.append(
                OrderTerminalNotification(
                    order=updated,
                    plan=plan,
                    workflow_id=wf_id,
                    node_ids=node_ids,
                    event_time=update.observed_at,
                )
            )
    return updated


def consume_continuous_update(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    market: MarketData,
    update: MarketUpdate,
    *,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> tuple[Order, ...]:
    """
    在统一行情调度的短写事务内消费一次连续竞价行情更新，按虚拟单元隔离并原子更新所有相关模拟委托。

    :param tx: 行情调度持有的活动写事务句柄；成交、消耗、账本与游标共同提交或回滚。
    :param store: 执行域模拟撮合存储协议。
    :param ledger: 资产账本接口。
    :param market: 行情与交易日历接口。
    :param update: 宿主判断后的市场行情更新事件。
    :return: 本次处理后的相关模拟原单元组。
    """
    if update.session is not None:
        return ()
    local = update.observed_at.astimezone(BEIJING)
    session_start = continuous_session_start(local)
    if market.trading_day(local.date()) != "open" or session_start is None:
        return ()
    stamp = update.stamp
    if update.status == "new" and stamp and (stamp.source_time or stamp.received_at) < session_start:
        return ()
    origins = _active_simulated_origins(tx, store, ledger, security=update.security, trading_date=local.date())
    if not origins:
        return ()
    return tuple(_match_order(tx, store, ledger, origin, update, notifications=notifications) for origin in origins)


def _terminate_eod(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    order: Order,
    *,
    plan: Plan | None = None,
    event_time: datetime | None = None,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> Order:
    ledger.release_remainder(tx, order.order_id)
    terminated = replace(
        order,
        termination="remainder_cancelled",
        cancel_state="none",
        reconciliation="reconciled",
        remaining_shares=0,
        waiting_reason=None,
    )
    store.save_order(tx, terminated)
    if notifications is not None and plan is not None and event_time is not None:
        wf_id, node_ids = _sim_plan_source_origin(tx, store, plan)
        notifications.append(
            OrderTerminalNotification(
                order=terminated,
                plan=plan,
                workflow_id=wf_id,
                node_ids=node_ids,
                event_time=event_time,
            )
        )
    return terminated


def _record_recovery_note(
    tx: WriteTx,
    store: SimMatchingStore,
    order: Order,
    remaining: int,
    effective_at: datetime,
    observed_at: datetime,
    reason: str,
) -> Order:
    existing = store.list_sim_matches(tx, order_id=order.order_id)
    last = existing[-1] if existing else None
    if (
        last is not None
        and last.mode == "continuous"
        and last.outcome == "waiting"
        and last.update_id is None
        and last.waiting_reason == reason
        and last.remaining_shares == remaining
        and last.cumulative_filled_shares == order.filled_shares
    ):
        if observed_at > last.observed_at:
            store.save_sim_match(tx, replace(last, observed_at=observed_at))
    else:
        store.save_sim_match(
            tx,
            SimulatedMatch(
                match_id=uuid4().hex,
                order_id=order.order_id,
                mode="continuous",
                outcome="waiting",
                update_id=None,
                effective_at=effective_at,
                observed_at=observed_at,
                quote_received_at=None,
                quote_source_time=None,
                quote_sequence=None,
                levels=(),
                filled_shares=0,
                filled_amount=_ZERO,
                fee_delta=_ZERO,
                cumulative_filled_shares=order.filled_shares,
                remaining_shares=remaining,
                waiting_reason=reason,
            ),
        )
    if order.waiting_reason != reason:
        updated = replace(order, waiting_reason=reason)
        store.save_order(tx, updated)
        return updated
    return order


def _match_auction_order(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    origin: OrderOrigin,
    update: MarketUpdate,
    session: AuctionSession,
    at: datetime,
    *,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> Order:
    order = origin.order
    plan = origin.plan
    effective_at = order.effective_at
    assert effective_at is not None and plan.cycle_id is not None
    if effective_at >= at:
        return order
    remaining = plan.shares - order.filled_shares
    if remaining <= 0:
        return order

    mode: AuctionMode = "open_auction" if session == "open" else "close_auction"
    session_label = "开盘集合竞价" if session == "open" else "收盘集合竞价"
    match_id = auction_match_id(order.order_id, mode, origin.trading_date)

    if store.find_sim_match(tx, match_id) is not None:
        if session == "close" and order.termination == "open":
            return _terminate_eod(tx, store, ledger, order)
        return order

    stamp = update.stamp
    auction = update.auction

    def record_unfilled(outcome: Literal["skipped", "waiting"], reason: str) -> Order:
        store.save_sim_match(
            tx,
            SimulatedMatch(
                match_id=match_id,
                order_id=order.order_id,
                mode=mode,
                outcome=outcome,
                update_id=update.update_id,
                effective_at=effective_at,
                observed_at=update.observed_at,
                quote_received_at=stamp.received_at if stamp else None,
                quote_source_time=stamp.source_time if stamp else None,
                quote_sequence=stamp.sequence if stamp else None,
                levels=(),
                auction_price=auction.price if auction else None,
                auction_shares=auction.shares if auction else None,
                filled_shares=0,
                filled_amount=_ZERO,
                fee_delta=_ZERO,
                cumulative_filled_shares=order.filled_shares,
                remaining_shares=remaining,
                waiting_reason=reason,
            ),
        )
        if session == "close":
            return _terminate_eod(
                tx,
                store,
                ledger,
                order,
                plan=plan,
                event_time=update.observed_at,
                notifications=notifications,
            )
        updated = replace(order, waiting_reason=reason)
        store.save_order(tx, updated)
        return updated

    if update.status == "duplicate":
        if session == "close" and order.termination == "open":
            return record_unfilled("skipped", f"{session_label}已处理，重复分发不再次消耗；余单日终终结并释放预占")
        return order

    invalid_auction = (
        update.status == "unavailable"
        or update.update_id is None
        or stamp is None
        or stamp.trading_date != origin.trading_date
        or auction is None
        or auction.price is None
        or auction.shares is None
        or not update.eligible_after(effective_at)
    )
    if invalid_auction:
        if update.problem is not None:
            base_reason = update.problem.message
        elif stamp is None or stamp.trading_date != origin.trading_date:
            base_reason = "竞价交易日或采集依据无效"
        elif auction is None or auction.price is None or auction.shares is None:
            base_reason = "缺少可靠的最终竞价价格或成交股数"
        else:
            base_reason = "不满足该场集合竞价时间资格"
        suffix = "未成交余量等待连续竞价" if session == "open" else "余单日终终结并释放预占"
        return record_unfilled("skipped", f"{session_label}跳过：{base_reason}；{suffix}")

    assert stamp is not None and auction is not None and auction.price is not None and auction.shares is not None
    assert update.update_id is not None
    auction_price = auction.price
    auction_shares = auction.shares
    unit_id = plan.position.unit_id
    cycle_id = plan.cycle_id

    price_ok = plan.limit_price >= auction_price if plan.side == "buy" else plan.limit_price <= auction_price
    consumed = store.get_sim_consumption(tx, unit_id, cycle_id, update.update_id, "auction", 0)
    available = max(0, auction_shares - consumed)
    fill_shares = min(remaining, available) if price_ok and available > 0 else 0

    if fill_shares == 0:
        if not price_ok:
            detail = (
                f"买入限价 {plan.limit_price} 低于{session_label}最终成交价 {auction_price}，未成交"
                if plan.side == "buy"
                else f"卖出限价 {plan.limit_price} 高于{session_label}最终成交价 {auction_price}，未成交"
            )
        elif auction_shares == 0:
            detail = f"{session_label}最终成交量为 0 股，未成交"
        else:
            detail = f"同单元已消耗本场{session_label}全部可用成交量，余量未成交"
        suffix = (
            f"余量 {remaining} 股进入连续竞价等待" if session == "open" else f"余量 {remaining} 股日终终结并释放预占"
        )
        return record_unfilled("waiting", f"{detail}，{suffix}")

    previous_shares = order.filled_shares
    previous_amount = order.filled_amount
    previous_fee = order.calculated_fee
    fill_amount = fill_amount_in_yuan(auction_price, fill_shares)
    fill_id = uuid5(NAMESPACE_URL, json.dumps(["sim_fill", order.order_id, update.update_id, "auction"])).hex
    booked: BookedFill | None = None
    if store.find_fill(tx, fill_id) is None:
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
        store.add_sim_consumption(tx, unit_id, cycle_id, update.update_id, "auction", 0, fill_shares)

    new_shares = previous_shares + fill_shares
    new_amount = previous_amount + fill_amount
    new_remaining = plan.shares - new_shares
    new_fee = ledger.cumulative_fee(plan.fee_rule, plan.side, new_amount, plan.position.security)
    fee_delta = new_fee - previous_fee

    if new_remaining == 0:
        outcome: Literal["filled", "partial"] = "filled"
        match_waiting_reason: str | None = None
        updated = replace(
            order,
            filled_shares=new_shares,
            filled_amount=new_amount,
            calculated_fee=new_fee,
            remaining_shares=0,
            termination="filled",
            reconciliation="reconciled",
            waiting_reason=None,
        )
    else:
        outcome = "partial"
        if session == "open":
            match_waiting_reason = f"开盘集合竞价部分成交，余量 {new_remaining} 股进入连续竞价等待"
        else:
            match_waiting_reason = f"收盘集合竞价部分成交，余量 {new_remaining} 股日终终结并释放预占"
        updated = replace(
            order,
            filled_shares=new_shares,
            filled_amount=new_amount,
            calculated_fee=new_fee,
            remaining_shares=new_remaining,
            waiting_reason=match_waiting_reason,
        )

    store.save_sim_match(
        tx,
        SimulatedMatch(
            match_id=match_id,
            order_id=order.order_id,
            mode=mode,
            outcome=outcome,
            update_id=update.update_id,
            effective_at=effective_at,
            observed_at=update.observed_at,
            quote_received_at=stamp.received_at,
            quote_source_time=stamp.source_time,
            quote_sequence=stamp.sequence,
            levels=(),
            auction_price=auction_price,
            auction_shares=auction_shares,
            filled_shares=fill_shares,
            filled_amount=fill_amount,
            fee_delta=fee_delta,
            cumulative_filled_shares=new_shares,
            remaining_shares=new_remaining,
            waiting_reason=match_waiting_reason,
        ),
    )
    if notifications is not None and booked is not None:
        wf_id, node_ids = _sim_plan_source_origin(tx, store, plan)
        notifications.append(
            OrderFillNotification(
                order_id=order.order_id,
                plan=plan,
                workflow_id=wf_id,
                node_ids=node_ids,
                fill=booked,
                is_first_fill=previous_shares == 0,
                cumulative_filled_shares=new_shares,
                cumulative_filled_amount=new_amount,
                event_time=update.observed_at,
            )
        )
    if session == "close" and new_remaining > 0:
        return _terminate_eod(
            tx,
            store,
            ledger,
            updated,
            plan=plan,
            event_time=update.observed_at,
            notifications=notifications,
        )
    store.save_order(tx, updated)
    if notifications is not None and updated.reconciliation == "reconciled":
        wf_id, node_ids = _sim_plan_source_origin(tx, store, plan)
        notifications.append(
            OrderTerminalNotification(
                order=updated,
                plan=plan,
                workflow_id=wf_id,
                node_ids=node_ids,
                event_time=update.observed_at,
            )
        )
    return updated


def consume_auction_update(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    market: MarketData,
    update: MarketUpdate,
    *,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> tuple[Order, ...]:
    """
    在统一行情调度的短写事务内消费一次开收盘集合竞价更新：
    按证券、交易日、场次唯一识别且同场至多撮合一次；收盘竞价处理后立即终结当日剩余模拟委托并释放预占。

    :param tx: 行情调度持有的活动写事务句柄。
    :param store: 执行域模拟撮合存储协议。
    :param ledger: 资产账本接口。
    :param market: 行情与交易日历接口。
    :param update: 宿主判断后的集合竞价更新事件。
    :return: 本次处理后的相关模拟原单元组。
    """
    session = update.session
    if session is None:
        return ()
    local = update.observed_at.astimezone(BEIJING)
    today = local.date()
    if market.trading_day(today) != "open":
        return ()
    at = auction_at(today, session)
    if local < at:
        return ()
    origins = _active_simulated_origins(tx, store, ledger, security=update.security, trading_date=today)
    if not origins:
        return ()
    return tuple(
        _match_auction_order(tx, store, ledger, origin, update, session, at, notifications=notifications)
        for origin in origins
    )


def consume_market_update(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    market: MarketData,
    update: MarketUpdate,
    *,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> tuple[Order, ...]:
    """
    统一消费连续竞价盘口或开收盘集合竞价更新事件。

    :param tx: 行情调度持有的活动写事务句柄。
    :param store: 执行域模拟撮合存储协议。
    :param ledger: 资产账本接口。
    :param market: 行情与交易日历接口。
    :param update: 宿主判断后的市场行情更新事件。
    :return: 本次处理后的相关模拟原单元组。
    """
    if update.session is None:
        return consume_continuous_update(tx, store, ledger, market, update, notifications=notifications)
    return consume_auction_update(tx, store, ledger, market, update, notifications=notifications)


def recover_simulated_orders(
    tx: WriteTx,
    store: SimMatchingStore,
    ledger: Ledger,
    now: datetime,
    *,
    on_startup: bool,
    notifications: list[OrderLifecycleNotification] | None = None,
) -> tuple[Order, ...]:
    """
    在重启恢复或跨日推进时处理未终结模拟委托：跨日终结前日余单并释放预占，同日重启按已错过的竞价场次记录跳过并继续跟踪。

    :param tx: 调用方活动写事务句柄。
    :param store: 执行域模拟撮合存储协议。
    :param ledger: 资产账本接口。
    :param now: 当前恢复或推进时刻。
    :param on_startup: 是否为工作台启动恢复阶段。
    :return: 本次处理并更新的模拟原单元组。
    """
    local = now.astimezone(BEIJING)
    today = local.date()
    origins = _active_simulated_origins(tx, store, ledger)
    if not origins:
        return ()
    results: list[Order] = []
    for origin in origins:
        order = origin.order
        plan = origin.plan
        effective_at = order.effective_at
        assert effective_at is not None
        remaining = plan.shares - order.filled_shares
        if remaining <= 0:
            done = replace(
                order, termination="filled", reconciliation="reconciled", remaining_shares=0, waiting_reason=None
            )
            store.save_order(tx, done)
            results.append(done)
            continue

        if origin.trading_date < today:
            close_id = auction_match_id(order.order_id, "close_auction", origin.trading_date)
            if store.find_sim_match(tx, close_id) is None:
                reason = (
                    "跨交易日恢复，跳过前日收盘集合竞价且不补算，终结前日余单并释放预占"
                    if on_startup
                    else "跨交易日自动终结前日余单并释放预占，不补算前日收盘集合竞价"
                )
                store.save_sim_match(
                    tx,
                    SimulatedMatch(
                        match_id=close_id,
                        order_id=order.order_id,
                        mode="close_auction",
                        outcome="skipped",
                        update_id=None,
                        effective_at=effective_at,
                        observed_at=now,
                        quote_received_at=None,
                        quote_source_time=None,
                        quote_sequence=None,
                        levels=(),
                        auction_price=None,
                        auction_shares=None,
                        filled_shares=0,
                        filled_amount=_ZERO,
                        fee_delta=_ZERO,
                        cumulative_filled_shares=order.filled_shares,
                        remaining_shares=remaining,
                        waiting_reason=reason,
                    ),
                )
            results.append(
                _terminate_eod(
                    tx,
                    store,
                    ledger,
                    order,
                    plan=plan,
                    event_time=now,
                    notifications=None if on_startup else notifications,
                )
            )
            continue

        if not on_startup or origin.trading_date != today:
            continue

        open_at = auction_at(today, "open")
        close_at = auction_at(today, "close")

        if local > close_at:
            if effective_at < open_at:
                open_id = auction_match_id(order.order_id, "open_auction", today)
                if store.find_sim_match(tx, open_id) is None:
                    store.save_sim_match(
                        tx,
                        SimulatedMatch(
                            match_id=open_id,
                            order_id=order.order_id,
                            mode="open_auction",
                            outcome="skipped",
                            update_id=None,
                            effective_at=effective_at,
                            observed_at=now,
                            quote_received_at=None,
                            quote_source_time=None,
                            quote_sequence=None,
                            levels=(),
                            auction_price=None,
                            auction_shares=None,
                            filled_shares=0,
                            filled_amount=_ZERO,
                            fee_delta=_ZERO,
                            cumulative_filled_shares=order.filled_shares,
                            remaining_shares=remaining,
                            waiting_reason="停机期间错过开盘集合竞价，跳过撮合且不补算",
                        ),
                    )
            close_id = auction_match_id(order.order_id, "close_auction", today)
            if store.find_sim_match(tx, close_id) is None:
                store.save_sim_match(
                    tx,
                    SimulatedMatch(
                        match_id=close_id,
                        order_id=order.order_id,
                        mode="close_auction",
                        outcome="skipped",
                        update_id=None,
                        effective_at=effective_at,
                        observed_at=now,
                        quote_received_at=None,
                        quote_source_time=None,
                        quote_sequence=None,
                        levels=(),
                        auction_price=None,
                        auction_shares=None,
                        filled_shares=0,
                        filled_amount=_ZERO,
                        fee_delta=_ZERO,
                        cumulative_filled_shares=order.filled_shares,
                        remaining_shares=remaining,
                        waiting_reason="停机期间错过收盘集合竞价，跳过撮合且不补算，余单日终终结并释放预占",
                    ),
                )
            results.append(
                _terminate_eod(
                    tx,
                    store,
                    ledger,
                    order,
                    plan=plan,
                    event_time=now,
                    notifications=None if on_startup else notifications,
                )
            )
            continue

        if local > open_at and effective_at < open_at:
            open_id = auction_match_id(order.order_id, "open_auction", today)
            if store.find_sim_match(tx, open_id) is None:
                reason = "停机期间错过开盘集合竞价，跳过撮合且不补算，余量等待后续新有效行情"
                store.save_sim_match(
                    tx,
                    SimulatedMatch(
                        match_id=open_id,
                        order_id=order.order_id,
                        mode="open_auction",
                        outcome="skipped",
                        update_id=None,
                        effective_at=effective_at,
                        observed_at=now,
                        quote_received_at=None,
                        quote_source_time=None,
                        quote_sequence=None,
                        levels=(),
                        auction_price=None,
                        auction_shares=None,
                        filled_shares=0,
                        filled_amount=_ZERO,
                        fee_delta=_ZERO,
                        cumulative_filled_shares=order.filled_shares,
                        remaining_shares=remaining,
                        waiting_reason=reason,
                    ),
                )
                updated = replace(order, waiting_reason=reason)
                store.save_order(tx, updated)
                results.append(updated)
                continue

        recovery_reason = (
            "工作台重启恢复跟踪，停机期间不撮合且不补算，等待 09:25 开盘集合竞价最终结果"
            if local <= open_at and effective_at < open_at
            else "工作台同日重启恢复跟踪，停机期间不撮合且不补算，等待新有效行情"
        )
        results.append(_record_recovery_note(tx, store, order, remaining, effective_at, now, recovery_reason))
    return tuple(results)


__all__ = [
    "INITIAL_WAITING_REASON",
    "AuctionMode",
    "SimBookSide",
    "SimMatchingStore",
    "SimulatedBaseline",
    "auction_match_id",
    "consume_auction_update",
    "consume_continuous_update",
    "consume_market_update",
    "continuous_demands",
    "matching_demands",
    "recover_simulated_orders",
]
