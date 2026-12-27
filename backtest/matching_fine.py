"""
精细模式回测撮合：按需拉取并复用单日历史分笔成交明细，剔除盘后固定价格交易，逐笔消耗流动性并在分钟结束时聚合派发委托事件。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import TYPE_CHECKING, Literal

from contracts.backtest import BacktestMatchingConfig
from contracts.common import BEIJING, Security, Side, price_tick
from contracts.data import HistoricalTradeTick
from contracts.execution import Order, Plan

from .matching_standard import (
    StandardBacktestMatcher,
    _round_executable_shares,
    _security_key,
    _slippage_delta,
    _step_capacity,
)

if TYPE_CHECKING:
    from .sandbox import BacktestSandbox

_MORNING_OPEN = time(9, 30)
_MORNING_FIRST_CHECKPOINT = time(9, 31)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_OPEN = time(13, 0)
_AFTERNOON_FIRST_CHECKPOINT = time(13, 1)
_CLOSE_AUCTION_WINDOW_START = time(14, 57)
_CLOSE_AUCTION_TIME = time(15, 0)
_READ_DEADLINE_BUFFER = timedelta(seconds=30)


@dataclass(frozen=True)
class _PreparedFineTick:
    tick: HistoricalTradeTick
    timestamp_bj: datetime
    buy_board_open: bool
    sell_board_open: bool


@dataclass(frozen=True)
class _FineDayBook:
    security: Security
    trading_date: date
    status: Literal["ready", "suspended", "missing_trades"]
    missing_reason: str | None
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    open_auction_unmatched_shares: int | None
    opening_ticks: tuple[_PreparedFineTick, ...]
    continuous_by_checkpoint: dict[datetime, tuple[_PreparedFineTick, ...]]
    closing_ticks: tuple[_PreparedFineTick, ...]


def _continuous_checkpoint_for_tick(ts_bj: datetime) -> datetime | None:
    day = ts_bj.date()
    t = ts_bj.time()
    if _MORNING_OPEN <= t <= _MORNING_CLOSE:
        if t <= _MORNING_FIRST_CHECKPOINT:
            return datetime.combine(day, _MORNING_FIRST_CHECKPOINT, BEIJING)
        base = datetime(day.year, day.month, day.day, t.hour, t.minute, tzinfo=BEIJING)
        return base if (t.second == 0 and t.microsecond == 0) else base + timedelta(minutes=1)
    if _AFTERNOON_OPEN <= t <= _CLOSE_AUCTION_WINDOW_START:
        if t <= _AFTERNOON_FIRST_CHECKPOINT:
            return datetime.combine(day, _AFTERNOON_FIRST_CHECKPOINT, BEIJING)
        base = datetime(day.year, day.month, day.day, t.hour, t.minute, tzinfo=BEIJING)
        return base if (t.second == 0 and t.microsecond == 0) else base + timedelta(minutes=1)
    return None


def _is_close_auction_tick(tick: HistoricalTradeTick, ts_bj: datetime) -> bool:
    if tick.kind == "closing_match":
        return True
    if tick.kind != "continuous":
        return False
    day = ts_bj.date()
    window_start = datetime.combine(day, _CLOSE_AUCTION_WINDOW_START, BEIJING)
    close_dt = datetime.combine(day, _CLOSE_AUCTION_TIME, BEIJING)
    return window_start < ts_bj <= close_dt


def _resolve_tick_fill_price(
    *,
    side: Side,
    limit_price: Decimal,
    tick_entry: _PreparedFineTick,
    upper_limit: Decimal | None,
    lower_limit: Decimal | None,
    open_auction_unmatched_shares: int | None,
    tick_unit: Decimal,
    config: BacktestMatchingConfig,
    mode: Literal["open_auction", "continuous", "close_auction"],
) -> tuple[Decimal | None, str | None]:
    tick_price = tick_entry.tick.price
    apply_slippage = mode == "continuous"

    if side == "buy":
        if upper_limit is not None and tick_price >= upper_limit:
            if not tick_entry.buy_board_open:
                return None, "涨停封板未开板，买单无法成交"
            if (
                mode == "open_auction"
                and open_auction_unmatched_shares is not None
                and open_auction_unmatched_shares > 0
            ):
                return None, "开盘集合竞价涨停封板，买单未成交"
        if tick_price > limit_price:
            return None, "分笔成交价高于买入限价，未触价成交"
        delta = _slippage_delta(tick_price, tick_unit, config) if apply_slippage else Decimal(0)
        slipped = tick_price + delta
        quantized = (slipped / tick_unit).to_integral_value(rounding=ROUND_CEILING) * tick_unit
        fill_price = min(limit_price, quantized)
        if upper_limit is not None:
            fill_price = min(fill_price, upper_limit)
        if lower_limit is not None:
            fill_price = max(fill_price, lower_limit)
        if fill_price > limit_price:
            return None, "买入限价低于当日有效成交下限，未成交"
        return fill_price, None

    if lower_limit is not None and tick_price <= lower_limit:
        if not tick_entry.sell_board_open:
            return None, "跌停封板未开板，卖单无法成交"
        if mode == "open_auction" and open_auction_unmatched_shares is not None and open_auction_unmatched_shares < 0:
            return None, "开盘集合竞价跌停封板，卖单未成交"
    if tick_price < limit_price:
        return None, "分笔成交价低于卖出限价，未触价成交"
    delta = _slippage_delta(tick_price, tick_unit, config) if apply_slippage else Decimal(0)
    slipped = tick_price - delta
    quantized = max(tick_unit, (slipped / tick_unit).to_integral_value(rounding=ROUND_FLOOR) * tick_unit)
    fill_price = max(limit_price, quantized)
    if lower_limit is not None:
        fill_price = max(fill_price, lower_limit)
    if upper_limit is not None:
        fill_price = min(fill_price, upper_limit)
    if fill_price < limit_price:
        return None, "卖出限价高于当日有效成交上限，未成交"
    return fill_price, None


class FineBacktestMatcher:
    """
    精细模式回测撮合器：仅在 `(证券, 交易日)` 实际出现符合当前检查点资格的在途委托时按需读取当日全天历史分笔成交序列。

    自动剔除 `15:05–15:30` 盘后固定价格成交，严格按晚于委托生效时刻的原始分笔顺序逐笔消耗可用流动性，
    并在整分钟检查点结束时由沙箱统一按顺序派发累计成交与终结委托事件。
    """

    def __init__(self, config: BacktestMatchingConfig | None = None) -> None:
        self._config = config if config is not None else BacktestMatchingConfig(matching_mode="fine")
        self._standard_fallback = StandardBacktestMatcher(self._config)
        self._day_books: dict[tuple[tuple[str, str], date], _FineDayBook] = {}

    @property
    def config(self) -> BacktestMatchingConfig:
        """
        返回当前精细模式撮合器锁定的撮合参数配置。
        """
        return self._config

    def on_open_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `09:25:00` 开盘集合竞价检查点按需拉取历史分笔并撮合允许参与开盘竞价的在途委托。
        """
        at_bj = at.astimezone(BEIJING)
        eligible: list[tuple[Plan, Order]] = []
        for plan, order in sandbox.active_orders_before(at_bj):
            if order.termination != "open" or not plan.rule.opening_auction:
                continue
            rem = order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            if rem > 0:
                eligible.append((plan, order))
        if not eligible:
            return
        self._match_checkpoint(sandbox, at_bj, eligible, mode="open_auction")

    def on_continuous_tick(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在连续竞价整分钟检查点按需扫描 `(at - 1m, at]` 内且严格晚于委托生效时刻的连续竞价分笔。
        """
        at_bj = at.astimezone(BEIJING)
        eligible: list[tuple[Plan, Order]] = []
        for plan, order in sandbox.active_orders_before(at_bj):
            if order.termination != "open":
                continue
            rem = order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            if rem > 0:
                eligible.append((plan, order))
        if not eligible:
            return
        self._match_checkpoint(sandbox, at_bj, eligible, mode="continuous")

    def on_close_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `15:00:00` 收盘集合竞价检查点按需扫描收盘竞价分笔并撮合符合资格的在途委托。
        """
        at_bj = at.astimezone(BEIJING)
        eligible: list[tuple[Plan, Order]] = []
        for plan, order in sandbox.active_orders_before(at_bj):
            if order.termination != "open":
                continue
            eff_time = order.effective_at.astimezone(BEIJING).time() if order.effective_at is not None else None
            if (
                eff_time is not None
                and _CLOSE_AUCTION_WINDOW_START <= eff_time < _CLOSE_AUCTION_TIME
                and not plan.rule.closing_auction
            ):
                continue
            rem = order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            if rem > 0:
                eligible.append((plan, order))
        if not eligible:
            return
        self._match_checkpoint(sandbox, at_bj, eligible, mode="close_auction")

    def _get_day_book(
        self,
        sandbox: BacktestSandbox,
        security: Security,
        trading_date: date,
        deadline: datetime,
    ) -> _FineDayBook:
        sec_key = _security_key(security)
        cache_key = (sec_key, trading_date)
        cached = self._day_books.get(cache_key)
        if cached is not None:
            return cached

        ctx = sandbox.pit_market.fine_matching_day_context(security, trading_date, deadline)
        raw_ticks = ctx.trades.ticks if ctx.trades is not None else ()
        regular_raw = sorted(
            (
                t
                for t in raw_ticks
                if t.kind != "after_hours_fixed" and t.shares > 0 and t.price.is_finite() and t.price > Decimal(0)
            ),
            key=lambda item: item.index,
        )

        if not regular_raw:
            status: Literal["suspended", "missing_trades"] = "suspended" if ctx.suspended else "missing_trades"
            reason = ctx.missing_reason or "历史分笔成交明细为空"
            empty_book = _FineDayBook(
                security=ctx.security,
                trading_date=trading_date,
                status=status,
                missing_reason=None if status == "suspended" else reason,
                upper_limit=ctx.upper_limit,
                lower_limit=ctx.lower_limit,
                open_auction_unmatched_shares=ctx.open_auction_unmatched_shares,
                opening_ticks=(),
                continuous_by_checkpoint={},
                closing_ticks=(),
            )
            self._day_books[cache_key] = empty_book
            return empty_book

        seen_below_upper = False
        seen_above_lower = False
        buy_open_flags = [True] * len(regular_raw)
        sell_open_flags = [True] * len(regular_raw)
        for idx in range(len(regular_raw) - 1, -1, -1):
            px = regular_raw[idx].price
            if ctx.upper_limit is not None:
                if px < ctx.upper_limit:
                    seen_below_upper = True
                buy_open_flags[idx] = seen_below_upper
            if ctx.lower_limit is not None:
                if px > ctx.lower_limit:
                    seen_above_lower = True
                sell_open_flags[idx] = seen_above_lower

        prepared_ticks = [
            _PreparedFineTick(
                tick=t,
                timestamp_bj=t.timestamp.astimezone(BEIJING),
                buy_board_open=buy_open_flags[idx],
                sell_board_open=sell_open_flags[idx],
            )
            for idx, t in enumerate(regular_raw)
        ]
        opening: list[_PreparedFineTick] = []
        closing: list[_PreparedFineTick] = []
        continuous_map: dict[datetime, list[_PreparedFineTick]] = defaultdict(list)

        for entry in prepared_ticks:
            if entry.tick.kind == "opening_match":
                opening.append(entry)
            elif _is_close_auction_tick(entry.tick, entry.timestamp_bj):
                closing.append(entry)
            elif entry.tick.kind == "continuous":
                checkpoint = _continuous_checkpoint_for_tick(entry.timestamp_bj)
                if checkpoint is not None:
                    continuous_map[checkpoint].append(entry)

        ready_book = _FineDayBook(
            security=ctx.security,
            trading_date=trading_date,
            status="ready",
            missing_reason=None,
            upper_limit=ctx.upper_limit,
            lower_limit=ctx.lower_limit,
            open_auction_unmatched_shares=ctx.open_auction_unmatched_shares,
            opening_ticks=tuple(opening),
            continuous_by_checkpoint={k: tuple(v) for k, v in continuous_map.items()},
            closing_ticks=tuple(closing),
        )
        self._day_books[cache_key] = ready_book
        return ready_book

    def _match_checkpoint(
        self,
        sandbox: BacktestSandbox,
        at_bj: datetime,
        eligible: list[tuple[Plan, Order]],
        *,
        mode: Literal["open_auction", "continuous", "close_auction"],
    ) -> None:
        trading_date = at_bj.date()
        deadline = at_bj + _READ_DEADLINE_BUFFER

        by_sec: dict[tuple[str, str], list[tuple[Plan, Order]]] = defaultdict(list)
        sec_order: list[tuple[str, str]] = []
        for plan, order in eligible:
            sec_key = _security_key(plan.position.security)
            if sec_key not in by_sec:
                sec_order.append(sec_key)
            by_sec[sec_key].append((plan, order))

        for sec_key in sec_order:
            sec_orders = by_sec[sec_key]
            sample_sec = sec_orders[0][0].position.security
            book = self._get_day_book(sandbox, sample_sec, trading_date, deadline)

            if book.status == "suspended":
                if mode == "open_auction":
                    msg = "开盘集合竞价无有效定盘价或证券停牌，余量转入连续竞价"
                elif mode == "continuous":
                    msg = "证券停牌或缺少当前分钟行情，未成交"
                else:
                    msg = None
                if msg is not None:
                    for _plan, order in sec_orders:
                        sandbox.update_order_waiting_reason(order.order_id, msg)
                continue

            if book.status == "missing_trades":
                missing_reason = book.missing_reason or "历史分笔成交明细缺失"
                if self._config.fine_fallback == "strict":
                    strict_reason = f"精细模式严格策略拒绝：缺少当日历史分笔数据（{missing_reason}）"
                    for _plan, order in sec_orders:
                        sandbox.fail_order_missing_trades(order.order_id, strict_reason, at=at_bj)
                    continue

                for plan, order in sec_orders:
                    sandbox.record_fine_downgrade(
                        plan.position.security,
                        trading_date,
                        order.order_id,
                        missing_reason,
                    )
                if mode == "open_auction":
                    self._standard_fallback.match_open_auction(sandbox, at_bj, orders=sec_orders)
                elif mode == "continuous":
                    self._standard_fallback.match_continuous_tick(sandbox, at_bj, orders=sec_orders)
                else:
                    self._standard_fallback.match_close_auction(sandbox, at_bj, orders=sec_orders)
                continue

            if mode == "open_auction":
                ticks = book.opening_ticks
            elif mode == "continuous":
                ticks = book.continuous_by_checkpoint.get(at_bj, ())
            else:
                ticks = book.closing_ticks

            if not ticks:
                if mode == "open_auction":
                    for _plan, order in sec_orders:
                        sandbox.update_order_waiting_reason(order.order_id, "开盘集合竞价无成交，余量转入连续竞价")
                elif mode == "continuous":
                    for _plan, order in sec_orders:
                        sandbox.update_order_waiting_reason(order.order_id, "当前分钟无历史分笔成交，未成交")
                continue

            self._match_ticks_for_security(
                sandbox=sandbox,
                at_bj=at_bj,
                book=book,
                sec_key=sec_key,
                sec_orders=sec_orders,
                ticks=ticks,
                mode=mode,
            )

    def _match_ticks_for_security(
        self,
        *,
        sandbox: BacktestSandbox,
        at_bj: datetime,
        book: _FineDayBook,
        sec_key: tuple[str, str],
        sec_orders: list[tuple[Plan, Order]],
        ticks: tuple[_PreparedFineTick, ...],
        mode: Literal["open_auction", "continuous", "close_auction"],
    ) -> None:
        remaining_by_order: dict[str, int] = {}
        filled_in_step: set[str] = set()
        last_reason_by_order: dict[str, str] = {}

        for plan, order in sec_orders:
            rem = order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            remaining_by_order[order.order_id] = rem

        for tick_entry in ticks:
            if all(rem <= 0 for rem in remaining_by_order.values()):
                break
            consumed_on_tick: Counter[tuple[str, tuple[str, str], Side]] = Counter()
            step_cap = _step_capacity(tick_entry.tick.shares, self._config.volume_participation_cap)

            for plan, order in sec_orders:
                oid = order.order_id
                rem = remaining_by_order[oid]
                if rem <= 0:
                    continue
                if order.effective_at is not None and tick_entry.timestamp_bj <= order.effective_at.astimezone(BEIJING):
                    continue

                sec = plan.position.security
                tick_unit = price_tick(sec)
                fill_price, block_reason = _resolve_tick_fill_price(
                    side=plan.side,
                    limit_price=plan.limit_price,
                    tick_entry=tick_entry,
                    upper_limit=book.upper_limit,
                    lower_limit=book.lower_limit,
                    open_auction_unmatched_shares=book.open_auction_unmatched_shares,
                    tick_unit=tick_unit,
                    config=self._config,
                    mode=mode,
                )
                if fill_price is None:
                    if block_reason is not None:
                        last_reason_by_order[oid] = block_reason
                    continue

                cap_key = (plan.position.unit_id, sec_key, plan.side)
                available = max(0, step_cap - consumed_on_tick[cap_key])
                fill_shares = _round_executable_shares(plan.shares, rem, available, sec, plan.side)
                if fill_shares <= 0:
                    last_reason_by_order[oid] = "受分笔成交量参与比例或最小成交步长约束，等待后续流动性"
                    continue

                consumed_on_tick[cap_key] += fill_shares
                remaining_by_order[oid] = rem - fill_shares
                filled_in_step.add(oid)
                filled_at = tick_entry.timestamp_bj if mode == "continuous" else at_bj
                sandbox.record_order_fill(
                    oid,
                    shares=fill_shares,
                    price=fill_price,
                    filled_at=filled_at,
                )

        if mode != "close_auction":
            for _plan, order in sec_orders:
                oid = order.order_id
                if oid in filled_in_step or remaining_by_order[oid] <= 0:
                    continue
                reason = last_reason_by_order.get(oid)
                if reason is not None:
                    if mode == "open_auction":
                        reason = f"{reason}，余量转入连续竞价"
                    sandbox.update_order_waiting_reason(oid, reason)
