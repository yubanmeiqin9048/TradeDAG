"""
标准模式回测撮合：开收盘集合竞价、连续竞价 1 分钟线与 240 点分时包络、跳数与基点滑点、涨跌停一字封板保护及单元流动性参与比例约束。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import TYPE_CHECKING

from contracts.backtest import BacktestMatchingConfig
from contracts.common import BEIJING, Security, Side, price_tick
from contracts.data import HistoricalMinuteBar
from contracts.execution import Order, Plan
from execution_rules.rules import quantity_rule
from market.point_in_time import (
    CloseAuctionMatchingSnapshot,
    MinuteMatchingSnapshot,
    OpenAuctionMatchingSnapshot,
)

if TYPE_CHECKING:
    from .sandbox import BacktestSandbox, BacktestTickMatcher

_CLOSE_AUCTION_WINDOW_START = time(14, 57)
_CLOSE_AUCTION_TIME = time(15, 0)
_READ_DEADLINE_BUFFER = timedelta(seconds=30)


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
    if side == "buy":
        if upper_limit is not None and bar.low == bar.high == upper_limit:
            return None, "一字涨停封板，买单无法成交"
        if bar.low > limit_price:
            return None, "分钟最低价高于买入限价，未触价成交"
        if bar.open < limit_price:
            slipped = bar.open + _slippage_delta(bar.open, tick, config)
            quantized = (slipped / tick).to_integral_value(rounding=ROUND_CEILING) * tick
            fill_price = min(limit_price, quantized)
        else:
            fill_price = limit_price
        if upper_limit is not None:
            fill_price = min(fill_price, upper_limit)
        if lower_limit is not None:
            fill_price = max(fill_price, lower_limit)
        if fill_price > limit_price:
            return None, "买入限价低于当日有效成交下限，未成交"
        return fill_price, None

    if lower_limit is not None and bar.low == bar.high == lower_limit:
        return None, "一字跌停封板，卖单无法成交"
    if bar.high < limit_price:
        return None, "分钟最高价低于卖出限价，未触价成交"
    if bar.open > limit_price:
        slipped = bar.open - _slippage_delta(bar.open, tick, config)
        quantized = max(tick, (slipped / tick).to_integral_value(rounding=ROUND_FLOOR) * tick)
        fill_price = max(limit_price, quantized)
    else:
        fill_price = limit_price
    if lower_limit is not None:
        fill_price = max(fill_price, lower_limit)
    if upper_limit is not None:
        fill_price = min(fill_price, upper_limit)
    if fill_price < limit_price:
        return None, "卖出限价高于当日有效成交上限，未成交"
    return fill_price, None


class StandardBacktestMatcher:
    """
    标准模式回测撮合器：基于 `09:25` 开盘竞价、`15:00` 收盘竞价及连续竞价 1 分钟线（含远期 240 点历史分时包络）执行限价委托撮合。

    支持普通股票（`0.01` 元）与场内 ETF（`0.001` 元）跳数或基点滑点、一字涨跌停封板保护及单步成交量参与比例上限；
    同一回测单元内同向委托按提交先后顺序共享单步可用流动性，不同回测单元互不消耗。
    亦支持传入子集委托供精细模式缺分笔降级时按 `(证券, 交易日)` 组合复用。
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

    def on_open_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `09:25:00` 开盘集合竞价检查点撮合截止前已生效且允许参与开盘竞价的在途委托。
        """
        self.match_open_auction(sandbox, at)

    def on_continuous_tick(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在连续竞价整分钟检查点撮合生效时刻严格早于 `at` 的在途委托。
        """
        self.match_continuous_tick(sandbox, at)

    def on_close_auction(self, sandbox: BacktestSandbox, at: datetime) -> None:
        """
        在 `15:00:00` 收盘集合竞价检查点撮合截止前已生效的在途委托。
        """
        self.match_close_auction(sandbox, at)

    def match_open_auction(
        self,
        sandbox: BacktestSandbox,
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
            if not plan.rule.opening_auction:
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

            if snap.suspended or snap.price is None or snap.price <= Decimal(0):
                sandbox.update_order_waiting_reason(
                    order.order_id, "开盘集合竞价无有效定盘价或证券停牌，余量转入连续竞价"
                )
                continue
            if snap.volume_shares is None or snap.volume_shares <= 0:
                sandbox.update_order_waiting_reason(order.order_id, "开盘集合竞价成交量为零，余量转入连续竞价")
                continue

            auction_price = snap.price
            auction_volume = snap.volume_shares

            if (
                plan.side == "buy"
                and snap.upper_limit is not None
                and auction_price >= snap.upper_limit
                and (snap.unmatched_shares is None or snap.unmatched_shares > 0)
            ):
                sandbox.update_order_waiting_reason(
                    order.order_id, "开盘集合竞价涨停封板，买单未成交，余量转入连续竞价"
                )
                continue
            if (
                plan.side == "sell"
                and snap.lower_limit is not None
                and auction_price <= snap.lower_limit
                and (snap.unmatched_shares is None or snap.unmatched_shares < 0)
            ):
                sandbox.update_order_waiting_reason(
                    order.order_id, "开盘集合竞价跌停封板，卖单未成交，余量转入连续竞价"
                )
                continue

            price_eligible = (
                plan.limit_price >= auction_price if plan.side == "buy" else plan.limit_price <= auction_price
            )
            if not price_eligible:
                sandbox.update_order_waiting_reason(order.order_id, "委托限价未达开盘集合竞价成交价，余量转入连续竞价")
                continue

            cap_key = (plan.position.unit_id, sec_key, plan.side)
            step_cap = _step_capacity(auction_volume, self._config.volume_participation_cap)
            available = max(0, step_cap - consumed[cap_key])
            fill_shares = _round_executable_shares(plan.shares, remaining, available, sec, plan.side)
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
        sandbox: BacktestSandbox,
        at: datetime,
        *,
        orders: Sequence[tuple[Plan, Order]] | None = None,
    ) -> None:
        """
        按 `at` 结束的已完成 1 分钟行情撮合指定或当前全部 `effective_at < at` 的在途委托。
        """
        candidates = orders if orders is not None else sandbox.active_orders_before(at)
        if not candidates:
            return
        deadline = at + _READ_DEADLINE_BUFFER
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
            sec = plan.position.security
            sec_key = _security_key(sec)
            snap = snapshots.get(sec_key)
            if snap is None:
                snap = sandbox.pit_market.minute_matching_snapshot(sec, at, deadline)
                snapshots[sec_key] = snap

            if snap.suspended or snap.bar is None:
                sandbox.update_order_waiting_reason(order.order_id, "证券停牌或缺少当前分钟行情，未成交")
                continue

            bar = snap.bar
            if bar.volume_shares is None or not bar.volume_shares.is_finite() or bar.volume_shares <= Decimal(0):
                sandbox.update_order_waiting_reason(order.order_id, "当前分钟成交量为零，未成交")
                continue
            market_volume = int(bar.volume_shares)
            if market_volume <= 0:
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
                    sandbox.update_order_waiting_reason(order.order_id, block_reason)
                continue

            cap_key = (plan.position.unit_id, sec_key, plan.side)
            step_cap = _step_capacity(market_volume, self._config.volume_participation_cap)
            prior = self._first_minute_consumed[cap_key] if at == self._first_minute_at else 0
            available = max(0, step_cap - consumed[cap_key] - prior)
            fill_shares = _round_executable_shares(plan.shares, remaining, available, sec, plan.side)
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
                filled_at=at,
            )

    def match_close_auction(
        self,
        sandbox: BacktestSandbox,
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
            eff_time = order.effective_at.astimezone(BEIJING).time() if order.effective_at is not None else None
            if (
                eff_time is not None
                and _CLOSE_AUCTION_WINDOW_START <= eff_time < _CLOSE_AUCTION_TIME
                and not plan.rule.closing_auction
            ):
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
                continue

            auction_price = snap.price
            auction_volume = snap.volume_shares

            if plan.side == "buy" and snap.upper_limit is not None and auction_price >= snap.upper_limit:
                continue
            if plan.side == "sell" and snap.lower_limit is not None and auction_price <= snap.lower_limit:
                continue

            price_eligible = (
                plan.limit_price >= auction_price if plan.side == "buy" else plan.limit_price <= auction_price
            )
            if not price_eligible:
                continue

            cap_key = (plan.position.unit_id, sec_key, plan.side)
            step_cap = _step_capacity(auction_volume, self._config.volume_participation_cap)
            available = max(0, step_cap - consumed[cap_key])
            fill_shares = _round_executable_shares(plan.shares, remaining, available, sec, plan.side)
            if fill_shares <= 0:
                continue

            consumed[cap_key] += fill_shares
            sandbox.record_order_fill(
                order.order_id,
                shares=fill_shares,
                price=auction_price,
                filled_at=at,
            )


def build_backtest_matcher(config: BacktestMatchingConfig) -> BacktestTickMatcher:
    """
    按回测撮合参数构造标准模式或精细模式回测撮合器实例。
    """
    if config.matching_mode == "fine":
        from .matching_fine import FineBacktestMatcher

        return FineBacktestMatcher(config)
    return StandardBacktestMatcher(config)
