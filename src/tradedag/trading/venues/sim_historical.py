"""
历史回测撮合场所：统一标准模式（1 分钟线 + 滑点 + 集合竞价）与精细模式（逐笔历史分笔成交）撮合器。
通过 HistoricalMatchHost 与 HistoricalMarketView 协议解耦回测沙箱实现。
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal, Protocol

from tradedag_sdk.data import HistoricalMinuteBar, HistoricalTradeTick, HistoricalTradeTimePrecision
from tradedag_sdk.types import BEIJING, Security, Side, price_tick

from tradedag.kernel.rules import quantity_rule
from tradedag.market.models import (
    CloseAuctionMatchingSnapshot,
    FineMatchingDayContext,
    MinuteMatchingSnapshot,
    OpenAuctionMatchingSnapshot,
)
from tradedag.trading.models import BacktestMatchingConfig, Order, Plan

_MORNING_OPEN = time(9, 30)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_OPEN = time(13, 0)
_CLOSE_AUCTION_WINDOW_START = time(14, 57)
_CLOSE_AUCTION_TIME = time(15, 0)
_READ_DEADLINE_BUFFER = timedelta(seconds=30)


class HistoricalMarketView(Protocol):
    """
    历史回测撮合器所需的只读时点历史行情视图协议。
    """

    def open_auction_matching_snapshot(
        self, security: Security, at: datetime, deadline: datetime
    ) -> OpenAuctionMatchingSnapshot: ...

    def minute_matching_snapshot(
        self, security: Security, bar_end: datetime, deadline: datetime
    ) -> MinuteMatchingSnapshot: ...

    def close_auction_matching_snapshot(
        self, security: Security, at: datetime, deadline: datetime
    ) -> CloseAuctionMatchingSnapshot: ...

    def fine_matching_day_context(
        self, security: Security, trading_date: date, deadline: datetime
    ) -> FineMatchingDayContext: ...


class HistoricalMatchHost(Protocol):
    """
    历史回测撮合器回调的沙箱宿主最小协议。
    """

    @property
    def pit_market(self) -> HistoricalMarketView: ...

    def active_orders_before(self, at: datetime) -> tuple[tuple[Plan, Order], ...]: ...

    def update_order_waiting_reason(self, order_id: str, reason: str) -> None: ...

    def record_order_impediment(self, order_id: str, reason: str, *, at: datetime, detail: str) -> None: ...

    def record_order_fill(self, order_id: str, *, shares: int, price: Decimal, filled_at: datetime) -> None: ...

    def fail_order_missing_trades(self, order_id: str, reason: str, *, at: datetime) -> None: ...

    def record_fine_downgrade(self, security: Security, trading_date: date, order_id: str, reason: str) -> None: ...

    def record_minute_precision_trade_day(self, trading_date: date) -> None: ...


class HistoricalTickMatcher(Protocol):
    """
    历史回测检查点撮合器协议：供回测沙箱在开盘竞价、连续竞价与收盘竞价检查点触发撮合。
    """

    @property
    def config(self) -> BacktestMatchingConfig: ...

    def on_open_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None: ...

    def on_continuous_tick(self, sandbox: HistoricalMatchHost, at: datetime) -> None: ...

    def on_close_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None: ...


def _security_key(security: Security) -> tuple[str, str]:
    return (security.market, security.code)


def _slippage_delta(base_price: Decimal, tick: Decimal, config: BacktestMatchingConfig) -> Decimal:
    if config.slippage_value <= Decimal(0):
        return Decimal(0)
    if config.slippage_mode == "ticks":
        steps = config.slippage_value.to_integral_value(rounding=ROUND_CEILING)
        return steps * tick
    raw_delta = base_price * config.slippage_value / Decimal(10000)
    steps = (raw_delta / tick).to_integral_value(rounding=ROUND_CEILING)
    return steps * tick


def _step_capacity(market_volume: int, cap: Decimal | None) -> int:
    if market_volume <= 0:
        return 0
    if cap is None:
        return market_volume
    return int((Decimal(market_volume) * cap).to_integral_value(rounding=ROUND_FLOOR))


def _round_executable_shares(
    plan_shares: int,
    remaining: int,
    available_liquidity: int,
    security: Security,
    side: Side,
) -> int:
    if remaining <= 0 or available_liquidity <= 0:
        return 0
    minimum, step, _maximum = quantity_rule(security)
    if side == "sell" and plan_shares < minimum:
        return remaining if available_liquidity >= remaining else 0
    if side == "sell" and available_liquidity >= remaining:
        return remaining
    raw_take = min(remaining, available_liquidity)
    return (raw_take // step) * step


def _record_price_impediment(
    sandbox: HistoricalMatchHost,
    order: Order,
    plan: Plan,
    reason: str,
    *,
    at: datetime,
    source: str,
    price: Decimal,
) -> str:
    side = "买入" if plan.side == "buy" else "卖出"
    detail = f"{source} {price} 元，{side}限价 {plan.limit_price} 元"
    sandbox.record_order_impediment(order.order_id, reason, at=at, detail=detail)
    return f"{reason}，{detail}"


def _match_volume(
    sandbox: HistoricalMatchHost,
    order: Order,
    plan: Plan,
    *,
    at: datetime,
    source: str,
    available: int,
    remaining: int,
) -> int:
    filled = _round_executable_shares(plan.shares, remaining, available, plan.position.security, plan.side)
    if filled < remaining:
        sandbox.record_order_impediment(
            order.order_id,
            "成交量或步长受限",
            at=at,
            detail=f"{source}可用 {available} 股/份，待成 {remaining} 股/份，本次成交 {filled} 股/份",
        )
    return filled


def _auction_block_reason(
    plan: Plan, price: Decimal, snapshot: OpenAuctionMatchingSnapshot | CloseAuctionMatchingSnapshot
) -> str | None:
    unmatched = snapshot.unmatched_shares if isinstance(snapshot, OpenAuctionMatchingSnapshot) else None
    if plan.side == "buy":
        if snapshot.upper_limit is not None and price >= snapshot.upper_limit and (unmatched is None or unmatched > 0):
            return "涨停封板"
        if plan.limit_price < price:
            return "未触价"
    else:
        if snapshot.lower_limit is not None and price <= snapshot.lower_limit and (unmatched is None or unmatched < 0):
            return "跌停封板"
        if plan.limit_price > price:
            return "未触价"
    return None


def _resolve_continuous_fill_price(
    *,
    side: Side,
    limit_price: Decimal,
    bar: HistoricalMinuteBar,
    upper_limit: Decimal | None,
    lower_limit: Decimal | None,
    tick: Decimal,
    config: BacktestMatchingConfig,
) -> tuple[Decimal | None, str | None]:
    effective_upper = upper_limit if (upper_limit is not None and upper_limit >= bar.low) else None
    effective_lower = lower_limit if (lower_limit is not None and lower_limit <= bar.high) else None
    if side == "buy":
        if effective_upper is not None and bar.low == bar.high == effective_upper:
            return None, "涨停封板"
        if bar.low > limit_price:
            return None, "未触价"
        if bar.open < limit_price:
            slipped = bar.open + _slippage_delta(bar.open, tick, config)
            quantized = (slipped / tick).to_integral_value(rounding=ROUND_CEILING) * tick
            fill_price = min(limit_price, quantized)
        else:
            fill_price = limit_price
        if effective_upper is not None:
            fill_price = min(fill_price, effective_upper)
        if effective_lower is not None:
            fill_price = max(fill_price, effective_lower)
        if fill_price > limit_price:
            return None, "限价超出交易限制"
        return fill_price, None

    if effective_lower is not None and bar.low == bar.high == effective_lower:
        return None, "跌停封板"
    if bar.high < limit_price:
        return None, "未触价"
    if bar.open > limit_price:
        slipped = bar.open - _slippage_delta(bar.open, tick, config)
        quantized = max(tick, (slipped / tick).to_integral_value(rounding=ROUND_FLOOR) * tick)
        fill_price = max(limit_price, quantized)
    else:
        fill_price = limit_price
    if effective_lower is not None:
        fill_price = max(fill_price, effective_lower)
    if effective_upper is not None:
        fill_price = min(fill_price, effective_upper)
    if fill_price < limit_price:
        return None, "限价超出交易限制"
    return fill_price, None


class StandardBacktestMatcher:
    """
    标准模式回测撮合器：基于 `09:25` 开盘竞价、`15:00` 收盘竞价及连续竞价 1 分钟线（含远期 240 点历史分时包络）执行限价委托撮合。
    """

    def __init__(self, config: BacktestMatchingConfig | None = None) -> None:
        self._first_minute_consumed: Counter[tuple[str, tuple[str, str], Side]] = Counter()
        self._first_minute_at: datetime | None = None
        self._config = config if config is not None else BacktestMatchingConfig()

    @property
    def config(self) -> BacktestMatchingConfig:
        """
        返回当前撮合器锁定的撮合参数配置。
        """
        return self._config

    def on_open_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
        """
        在 `09:25:00` 开盘集合竞价检查点撮合截止前已生效且允许参与开盘竞价的在途委托。
        """
        self.match_open_auction(sandbox, at)

    def on_continuous_tick(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
        """
        在连续竞价整分钟检查点撮合生效时刻不晚于该分钟起点的在途委托；亚分钟检查点不执行标准模式撮合。
        """
        self.match_continuous_tick(sandbox, at)

    def on_close_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
        """
        在 `15:00:00` 收盘集合竞价检查点撮合截止前已生效的在途委托。
        """
        self.match_close_auction(sandbox, at)

    def match_open_auction(
        self,
        sandbox: HistoricalMatchHost,
        at: datetime,
        *,
        orders: Sequence[tuple[Plan, Order]] | None = None,
    ) -> None:
        """
        按 `09:25` 开盘竞价价量撮合指定或当前全部符合资格的在途委托；未成交余量继续保留进入连续竞价。
        """
        candidates = orders if orders is not None else sandbox.active_orders_before(at)
        if not candidates:
            return
        deadline = at + _READ_DEADLINE_BUFFER
        first_minute_at = at.replace(hour=9, minute=31)
        if self._first_minute_at != first_minute_at:
            self._first_minute_consumed.clear()
            self._first_minute_at = first_minute_at
        snapshots: dict[tuple[str, str], OpenAuctionMatchingSnapshot] = {}
        consumed: Counter[tuple[str, tuple[str, str], Side]] = Counter()

        for plan, order in candidates:
            if order.termination != "open":
                continue
            remaining = (
                order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            )
            if remaining <= 0:
                continue
            sec = plan.position.security
            sec_key = _security_key(sec)
            snap = snapshots.get(sec_key)
            if snap is None:
                snap = sandbox.pit_market.open_auction_matching_snapshot(sec, at, deadline)
                snapshots[sec_key] = snap

            if snap.volume_shares == 0:
                sandbox.record_order_impediment(order.order_id, "无成交量", at=at, detail="开盘集合竞价成交量为零")
            elif snap.suspended:
                sandbox.record_order_impediment(order.order_id, "停牌或无行情", at=at, detail="开盘集合竞价无有效行情")
            if snap.suspended or snap.price is None or snap.price <= Decimal(0):
                sandbox.update_order_waiting_reason(
                    order.order_id, "开盘集合竞价无有效定盘价或证券停牌，余量转入连续竞价"
                )
                continue
            if snap.volume_shares is None or snap.volume_shares <= 0:
                sandbox.update_order_waiting_reason(order.order_id, "开盘集合竞价无有效成交量，余量转入连续竞价")
                continue

            auction_price = snap.price
            auction_volume = snap.volume_shares

            reason = _auction_block_reason(plan, auction_price, snap)
            if reason is not None:
                message = _record_price_impediment(
                    sandbox, order, plan, reason, at=at, source="开盘集合竞价", price=auction_price
                )
                sandbox.update_order_waiting_reason(order.order_id, f"{message}，余量转入连续竞价")
                continue

            cap_key = (plan.position.unit_id, sec_key, plan.side)
            step_cap = _step_capacity(auction_volume, self._config.volume_participation_cap)
            available = max(0, step_cap - consumed[cap_key])
            fill_shares = _match_volume(
                sandbox, order, plan, at=at, source="开盘集合竞价", available=available, remaining=remaining
            )
            if fill_shares <= 0:
                sandbox.update_order_waiting_reason(
                    order.order_id, "受开盘竞价成交量参与比例或最小步长约束未成交，余量转入连续竞价"
                )
                continue

            if snap.volume_from_first_minute:
                self._first_minute_consumed[cap_key] += fill_shares
            consumed[cap_key] += fill_shares
            sandbox.record_order_fill(
                order.order_id,
                shares=fill_shares,
                price=auction_price,
                filled_at=at,
            )

    def match_continuous_tick(
        self,
        sandbox: HistoricalMatchHost,
        at: datetime,
        *,
        orders: Sequence[tuple[Plan, Order]] | None = None,
    ) -> None:
        """
        按 `at` 结束的已完成 1 分钟行情撮合指定或当前全部 `effective_at <= at - 1m` 的在途委托；`at` 非整分钟时直接返回。
        """
        at_bj = at.astimezone(BEIJING)
        if at_bj.second != 0 or at_bj.microsecond != 0:
            return
        candidates = orders if orders is not None else sandbox.active_orders_before(at_bj)
        if not candidates:
            return
        expected_bar_start = at_bj - timedelta(minutes=1)
        deadline = at_bj + _READ_DEADLINE_BUFFER
        snapshots: dict[tuple[str, str], MinuteMatchingSnapshot] = {}
        consumed: Counter[tuple[str, tuple[str, str], Side]] = Counter()

        for plan, order in candidates:
            if order.termination != "open":
                continue
            remaining = (
                order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            )
            if remaining <= 0:
                continue
            if order.effective_at is not None and order.effective_at.astimezone(BEIJING) > expected_bar_start:
                sandbox.update_order_waiting_reason(
                    order.order_id, "委托于当前分钟内生效，标准模式顺延至下一完整分钟撮合"
                )
                continue
            sec = plan.position.security
            sec_key = _security_key(sec)
            snap = snapshots.get(sec_key)
            if snap is None:
                snap = sandbox.pit_market.minute_matching_snapshot(sec, at_bj, deadline)
                snapshots[sec_key] = snap

            if snap.suspended or snap.bar is None:
                if snap.suspended:
                    sandbox.record_order_impediment(order.order_id, "停牌或无行情", at=at_bj, detail="无有效分钟行情")
                sandbox.update_order_waiting_reason(order.order_id, "证券停牌或缺少当前分钟行情，未成交")
                continue

            bar = snap.bar
            if order.effective_at is not None and order.effective_at.astimezone(BEIJING) > bar.start.astimezone(
                BEIJING
            ):
                sandbox.update_order_waiting_reason(
                    order.order_id, "委托于当前分钟内生效，标准模式顺延至下一完整分钟撮合"
                )
                continue
            if bar.volume_shares is None or not bar.volume_shares.is_finite() or bar.volume_shares < 0:
                sandbox.update_order_waiting_reason(order.order_id, "当前分钟缺少有效成交量，未成交")
                continue
            market_volume = int(bar.volume_shares)
            if market_volume == 0:
                sandbox.record_order_impediment(order.order_id, "无成交量", at=at_bj, detail="当前分钟成交量为零")
                sandbox.update_order_waiting_reason(order.order_id, "当前分钟成交量为零，未成交")
                continue

            tick = price_tick(sec)
            fill_price, block_reason = _resolve_continuous_fill_price(
                side=plan.side,
                limit_price=plan.limit_price,
                bar=bar,
                upper_limit=snap.upper_limit,
                lower_limit=snap.lower_limit,
                tick=tick,
                config=self._config,
            )
            if fill_price is None:
                if block_reason is not None:
                    message = _record_price_impediment(
                        sandbox,
                        order,
                        plan,
                        block_reason,
                        at=at_bj,
                        source="分钟最低价" if plan.side == "buy" else "分钟最高价",
                        price=bar.low if plan.side == "buy" else bar.high,
                    )
                    sandbox.update_order_waiting_reason(order.order_id, message)
                continue

            cap_key = (plan.position.unit_id, sec_key, plan.side)
            step_cap = _step_capacity(market_volume, self._config.volume_participation_cap)
            prior = self._first_minute_consumed[cap_key] if at_bj == self._first_minute_at else 0
            available = max(0, step_cap - consumed[cap_key] - prior)
            fill_shares = _match_volume(
                sandbox, order, plan, at=at_bj, source="当前分钟", available=available, remaining=remaining
            )
            if fill_shares <= 0:
                sandbox.update_order_waiting_reason(
                    order.order_id, "受单步成交量参与比例或最小成交步长约束，等待后续流动性"
                )
                continue

            consumed[cap_key] += fill_shares
            sandbox.record_order_fill(
                order.order_id,
                shares=fill_shares,
                price=fill_price,
                filled_at=at_bj,
            )

    def match_close_auction(
        self,
        sandbox: HistoricalMatchHost,
        at: datetime,
        *,
        orders: Sequence[tuple[Plan, Order]] | None = None,
    ) -> None:
        """
        按 `15:00` 收盘集合竞价价量撮合指定或当前全部符合资格的在途委托。
        """
        candidates = orders if orders is not None else sandbox.active_orders_before(at)
        if not candidates:
            return
        deadline = at + _READ_DEADLINE_BUFFER
        snapshots: dict[tuple[str, str], CloseAuctionMatchingSnapshot] = {}
        consumed: Counter[tuple[str, tuple[str, str], Side]] = Counter()

        for plan, order in candidates:
            if order.termination != "open":
                continue
            remaining = (
                order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            )
            if remaining <= 0:
                continue
            sec = plan.position.security
            sec_key = _security_key(sec)
            snap = snapshots.get(sec_key)
            if snap is None:
                snap = sandbox.pit_market.close_auction_matching_snapshot(sec, at, deadline)
                snapshots[sec_key] = snap

            if (
                snap.suspended
                or snap.price is None
                or snap.price <= Decimal(0)
                or snap.volume_shares is None
                or snap.volume_shares <= 0
            ):
                if snap.volume_shares == 0:
                    sandbox.record_order_impediment(order.order_id, "无成交量", at=at, detail="收盘集合竞价成交量为零")
                elif snap.suspended:
                    sandbox.record_order_impediment(
                        order.order_id, "停牌或无行情", at=at, detail="收盘集合竞价无有效行情"
                    )
                continue

            auction_price = snap.price
            auction_volume = snap.volume_shares

            reason = _auction_block_reason(plan, auction_price, snap)
            if reason is not None:
                _record_price_impediment(
                    sandbox, order, plan, reason, at=at, source="收盘集合竞价", price=auction_price
                )
                continue

            cap_key = (plan.position.unit_id, sec_key, plan.side)
            step_cap = _step_capacity(auction_volume, self._config.volume_participation_cap)
            available = max(0, step_cap - consumed[cap_key])
            fill_shares = _match_volume(
                sandbox, order, plan, at=at, source="收盘集合竞价", available=available, remaining=remaining
            )
            if fill_shares <= 0:
                continue

            consumed[cap_key] += fill_shares
            sandbox.record_order_fill(
                order.order_id,
                shares=fill_shares,
                price=auction_price,
                filled_at=at,
            )


@dataclass(frozen=True)
class _PreparedFineTick:
    tick: HistoricalTradeTick
    effective_timestamp_bj: datetime


@dataclass(frozen=True)
class _FineDayBook:
    security: Security
    trading_date: date
    status: Literal["ready", "suspended", "missing_trades"]
    missing_reason: str | None
    timestamp_precision: HistoricalTradeTimePrecision
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    opening_ticks: tuple[_PreparedFineTick, ...]
    continuous_ticks: tuple[_PreparedFineTick, ...]
    continuous_timestamps: tuple[datetime, ...]
    closing_ticks: tuple[_PreparedFineTick, ...]


def _is_continuous_trade_time(ts_bj: datetime) -> bool:
    t = ts_bj.time()
    return (_MORNING_OPEN <= t <= _MORNING_CLOSE) or (_AFTERNOON_OPEN <= t <= _CLOSE_AUCTION_WINDOW_START)


def _prepare_continuous_ticks(
    raw_continuous: Sequence[tuple[HistoricalTradeTick, datetime]],
    precision: HistoricalTradeTimePrecision,
) -> tuple[tuple[_PreparedFineTick, ...], tuple[datetime, ...]]:
    if precision == "second":
        prepared = [_PreparedFineTick(tick=t, effective_timestamp_bj=ts_bj) for t, ts_bj in raw_continuous]
    else:
        grouped: dict[datetime, list[HistoricalTradeTick]] = {}
        for t, ts_bj in raw_continuous:
            minute_floor = ts_bj.replace(second=0, microsecond=0)
            grouped.setdefault(minute_floor, []).append(t)
        prepared = []
        for minute_floor, bucket in grouped.items():
            if minute_floor.time() in (_MORNING_CLOSE, _CLOSE_AUCTION_WINDOW_START):
                for t in bucket:
                    prepared.append(_PreparedFineTick(tick=t, effective_timestamp_bj=minute_floor))
            else:
                bucket_len = len(bucket)
                for idx, t in enumerate(bucket):
                    offset_us = ((idx + 1) * 60_000_000) // bucket_len
                    effective_ts = minute_floor + timedelta(microseconds=offset_us)
                    prepared.append(_PreparedFineTick(tick=t, effective_timestamp_bj=effective_ts))
    prepared.sort(key=lambda entry: entry.effective_timestamp_bj)
    continuous_tuple = tuple(prepared)
    timestamps_tuple = tuple(entry.effective_timestamp_bj for entry in continuous_tuple)
    return continuous_tuple, timestamps_tuple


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
    tick_unit: Decimal,
    config: BacktestMatchingConfig,
    mode: Literal["open_auction", "continuous", "close_auction"],
) -> tuple[Decimal | None, str | None]:
    tick_price = tick_entry.tick.price
    effective_upper = upper_limit if (upper_limit is not None and upper_limit >= tick_price) else None
    effective_lower = lower_limit if (lower_limit is not None and lower_limit <= tick_price) else None
    apply_slippage = mode == "continuous"

    if side == "buy":
        if effective_upper is not None and tick_price >= effective_upper:
            return None, "涨停封板"
        if tick_price > limit_price:
            return None, "未触价"
        delta = _slippage_delta(tick_price, tick_unit, config) if apply_slippage else Decimal(0)
        slipped = tick_price + delta
        quantized = (slipped / tick_unit).to_integral_value(rounding=ROUND_CEILING) * tick_unit
        fill_price = min(limit_price, quantized)
        if effective_upper is not None:
            fill_price = min(fill_price, effective_upper)
        if effective_lower is not None:
            fill_price = max(fill_price, effective_lower)
        if fill_price > limit_price:
            return None, "限价超出交易限制"
        return fill_price, None

    if effective_lower is not None and tick_price <= effective_lower:
        return None, "跌停封板"
    if tick_price < limit_price:
        return None, "未触价"
    delta = _slippage_delta(tick_price, tick_unit, config) if apply_slippage else Decimal(0)
    slipped = tick_price - delta
    quantized = max(tick_unit, (slipped / tick_unit).to_integral_value(rounding=ROUND_FLOOR) * tick_unit)
    fill_price = max(limit_price, quantized)
    if effective_lower is not None:
        fill_price = max(fill_price, effective_lower)
    if effective_upper is not None:
        fill_price = min(fill_price, effective_upper)
    if fill_price < limit_price:
        return None, "限价超出交易限制"
    return fill_price, None


class FineBacktestMatcher:
    """
    精细模式回测撮合器：仅在 `(证券, 交易日)` 实际出现符合当前检查点资格的在途委托时按需读取当日全天历史分笔成交序列。
    """

    def __init__(self, config: BacktestMatchingConfig | None = None) -> None:
        self._config = config if config is not None else BacktestMatchingConfig(matching_mode="fine")
        self._standard_fallback = StandardBacktestMatcher(self._config)
        self._trading_date: date | None = None
        self._day_books: dict[tuple[str, str], _FineDayBook] = {}
        self._continuous_cursors: dict[tuple[str, str], int] = {}

    @property
    def config(self) -> BacktestMatchingConfig:
        """
        返回当前精细模式撮合器锁定的撮合参数配置。
        """
        return self._config

    def on_open_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
        """
        在 `09:25:00` 开盘集合竞价检查点按需拉取历史分笔并撮合允许参与开盘竞价的在途委托。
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
        self._match_checkpoint(sandbox, at_bj, eligible, mode="open_auction")

    def on_continuous_tick(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
        """
        在连续竞价检查点按需增量扫描截至 `at`（含）且严格晚于委托生效时刻的连续竞价分笔。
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

    def on_close_auction(self, sandbox: HistoricalMatchHost, at: datetime) -> None:
        """
        在 `15:00:00` 收盘集合竞价检查点按需扫描收盘竞价分笔并撮合符合资格的在途委托。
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
        self._match_checkpoint(sandbox, at_bj, eligible, mode="close_auction")

    def _get_day_book(
        self,
        sandbox: HistoricalMatchHost,
        security: Security,
        trading_date: date,
        deadline: datetime,
    ) -> _FineDayBook:
        # 回测按交易日顺序推进，昨天的分笔和游标不会再参与撮合。
        if trading_date != self._trading_date:
            self._day_books.clear()
            self._continuous_cursors.clear()
            self._trading_date = trading_date
        sec_key = _security_key(security)
        cached = self._day_books.get(sec_key)
        if cached is not None:
            return cached

        ctx = sandbox.pit_market.fine_matching_day_context(security, trading_date, deadline)
        precision: HistoricalTradeTimePrecision = ctx.trades.timestamp_precision if ctx.trades is not None else "second"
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
                timestamp_precision=precision,
                upper_limit=ctx.upper_limit,
                lower_limit=ctx.lower_limit,
                opening_ticks=(),
                continuous_ticks=(),
                continuous_timestamps=(),
                closing_ticks=(),
            )
            self._day_books[sec_key] = empty_book
            return empty_book

        opening: list[_PreparedFineTick] = []
        closing: list[_PreparedFineTick] = []
        raw_continuous: list[tuple[HistoricalTradeTick, datetime]] = []

        for t in regular_raw:
            ts_bj = t.timestamp.astimezone(BEIJING)
            if t.kind == "opening_match":
                opening.append(_PreparedFineTick(tick=t, effective_timestamp_bj=ts_bj))
            elif _is_close_auction_tick(t, ts_bj):
                closing.append(_PreparedFineTick(tick=t, effective_timestamp_bj=ts_bj))
            elif t.kind == "continuous" and _is_continuous_trade_time(ts_bj):
                raw_continuous.append((t, ts_bj))

        continuous_ticks, continuous_timestamps = _prepare_continuous_ticks(raw_continuous, precision)
        ready_book = _FineDayBook(
            security=ctx.security,
            trading_date=trading_date,
            status="ready",
            missing_reason=None,
            timestamp_precision=precision,
            upper_limit=ctx.upper_limit,
            lower_limit=ctx.lower_limit,
            opening_ticks=tuple(opening),
            continuous_ticks=continuous_ticks,
            continuous_timestamps=continuous_timestamps,
            closing_ticks=tuple(closing),
        )
        self._day_books[sec_key] = ready_book
        return ready_book

    def _match_checkpoint(
        self,
        sandbox: HistoricalMatchHost,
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
                    msg: str | None = "开盘集合竞价无有效定盘价或证券停牌，余量转入连续竞价"
                elif mode == "continuous":
                    msg = "证券停牌或缺少当前分钟行情，未成交"
                else:
                    msg = None
                for _plan, order in sec_orders:
                    sandbox.record_order_impediment(
                        order.order_id, "停牌或无行情", at=at_bj, detail="当日无有效交易记录"
                    )
                    if msg is not None:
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
                if book.timestamp_precision == "minute" and book.continuous_ticks:
                    sandbox.record_minute_precision_trade_day(trading_date)
                start_idx = self._continuous_cursors.get(sec_key, 0)
                end_idx = bisect_right(book.continuous_timestamps, at_bj, lo=start_idx)
                self._continuous_cursors[sec_key] = end_idx
                effective_times = [
                    order.effective_at.astimezone(BEIJING)
                    for _plan, order in sec_orders
                    if order.effective_at is not None
                ]
                if len(effective_times) == len(sec_orders):
                    scan_lo = bisect_right(book.continuous_timestamps, min(effective_times), lo=start_idx, hi=end_idx)
                else:
                    scan_lo = start_idx
                ticks = book.continuous_ticks[scan_lo:end_idx]
            else:
                ticks = book.closing_ticks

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
        sandbox: HistoricalMatchHost,
        at_bj: datetime,
        book: _FineDayBook,
        sec_key: tuple[str, str],
        sec_orders: list[tuple[Plan, Order]],
        ticks: tuple[_PreparedFineTick, ...],
        mode: Literal["open_auction", "continuous", "close_auction"],
    ) -> None:
        remaining_by_order: dict[str, int] = {}
        filled_in_step: set[str] = set()
        saw_causal_tick: set[str] = set()
        last_reason_by_order: dict[str, str] = {}

        for plan, order in sec_orders:
            rem = order.remaining_shares if order.remaining_shares is not None else (plan.shares - order.filled_shares)
            remaining_by_order[order.order_id] = rem

        for tick_entry in ticks:
            if all(rem <= 0 for rem in remaining_by_order.values()):
                break
            consumed_on_tick: Counter[tuple[str, tuple[str, str], Side]] = Counter()
            step_cap = _step_capacity(tick_entry.tick.shares, self._config.volume_participation_cap)
            tick_at = tick_entry.effective_timestamp_bj if mode == "continuous" else at_bj

            for plan, order in sec_orders:
                oid = order.order_id
                rem = remaining_by_order[oid]
                if rem <= 0:
                    continue
                if (
                    order.effective_at is not None
                    and tick_entry.effective_timestamp_bj <= order.effective_at.astimezone(BEIJING)
                ):
                    continue
                saw_causal_tick.add(oid)

                sec = plan.position.security
                tick_unit = price_tick(sec)
                fill_price, block_reason = _resolve_tick_fill_price(
                    side=plan.side,
                    limit_price=plan.limit_price,
                    tick_entry=tick_entry,
                    upper_limit=book.upper_limit,
                    lower_limit=book.lower_limit,
                    tick_unit=tick_unit,
                    config=self._config,
                    mode=mode,
                )
                if fill_price is None:
                    if block_reason is not None:
                        last_reason_by_order[oid] = _record_price_impediment(
                            sandbox,
                            order,
                            plan,
                            block_reason,
                            at=tick_at,
                            source="分笔成交价",
                            price=tick_entry.tick.price,
                        )
                    continue

                cap_key = (plan.position.unit_id, sec_key, plan.side)
                available = max(0, step_cap - consumed_on_tick[cap_key])
                fill_shares = _match_volume(
                    sandbox, order, plan, at=tick_at, source="当前分笔", available=available, remaining=rem
                )
                if fill_shares <= 0:
                    last_reason_by_order[oid] = "受分笔成交量参与比例或最小成交步长约束，等待后续流动性"
                    continue

                consumed_on_tick[cap_key] += fill_shares
                remaining_by_order[oid] = rem - fill_shares
                filled_in_step.add(oid)
                sandbox.record_order_fill(
                    oid,
                    shares=fill_shares,
                    price=fill_price,
                    filled_at=tick_at,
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
                elif oid not in saw_causal_tick:
                    if mode == "open_auction":
                        reason = "开盘集合竞价无成交，余量转入连续竞价"
                    else:
                        reason = "本次检查区间内无委托生效后的分笔成交"
                    sandbox.record_order_impediment(oid, "无分笔成交", at=at_bj, detail=reason)
                    sandbox.update_order_waiting_reason(oid, reason)


def build_backtest_matcher(config: BacktestMatchingConfig) -> HistoricalTickMatcher:
    """
    按回测撮合参数构造标准模式或精细模式回测撮合器实例。
    """
    if config.matching_mode == "fine":
        return FineBacktestMatcher(config)
    return StandardBacktestMatcher(config)


__all__ = [
    "FineBacktestMatcher",
    "HistoricalMarketView",
    "HistoricalMatchHost",
    "HistoricalTickMatcher",
    "StandardBacktestMatcher",
    "build_backtest_matcher",
]
