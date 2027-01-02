from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from functools import cached_property

from tradedag_sdk.types import BEIJING

from tradedag.kernel.rules import CENT, ZERO
from tradedag.trading.models import ExecutionStats, FeeStats, OverviewBucketStat, OverviewDistributions, TradeStats

_RATE_QUANT = Decimal("0.0001")


@dataclass(frozen=True)
class TradeSample:
    """
    按成交顺序提供的卖出平仓样本。净收益已扣买卖费用，成本包含买入费用，买入信息取最早匹配的批次。
    无时区的买入时刻按北京时间解释。
    """

    order_id: str
    pnl: Decimal
    cost: Decimal
    buy_at: datetime | None
    buy_date: date | None
    holding_trading_days: int | None

    @cached_property
    def _raw_return(self) -> Decimal | None:
        return self.pnl / self.cost if self.cost > ZERO else None

    def return_rate(self, quant: Decimal = _RATE_QUANT) -> Decimal | None:
        """
        返回按指定精度舍入的净收益率，成本非正时为空。
        """
        return self._raw_return.quantize(quant, rounding=ROUND_HALF_UP) if self._raw_return is not None else None


@dataclass(frozen=True)
class FeeSample:
    """
    一笔买入或卖出成交的金额、实际扣费与该原单适用的佣金规则。金额和费用均以元计。
    """

    order_id: str
    amount: Decimal
    fee: Decimal
    commission_rate: Decimal
    minimum_commission: Decimal


@dataclass(frozen=True)
class ExecutionSample:
    """
    一张已提交原单的委托数量与累计成交数量，含未成交原单。
    """

    shares: int
    filled_shares: int


def rate(numerator: Decimal | int, denominator: Decimal | int, quant: Decimal = _RATE_QUANT) -> Decimal | None:
    """
    按指定精度四舍五入，默认保留四位小数，分母非正时为空。
    """
    if denominator <= 0:
        return None
    return (Decimal(numerator) / denominator).quantize(quant, rounding=ROUND_HALF_UP)


def basis_points(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    """
    以基点表示比例并保留两位小数，分母非正时为空。
    """
    return rate(numerator * 10000, denominator, CENT)


def by_order(samples: Sequence[TradeSample]) -> tuple[TradeSample, ...]:
    """
    逐单累加净收益与成本，保留首笔对应的买入批次信息，按原单最后一次成交的先后顺序返回。
    """
    orders: dict[str, TradeSample] = {}
    for sample in samples:
        previous = orders.pop(sample.order_id, None)
        if previous is None:
            orders[sample.order_id] = sample
        else:
            orders[sample.order_id] = replace(
                previous,
                pnl=previous.pnl + sample.pnl,
                cost=previous.cost + sample.cost,
                holding_trading_days=(
                    previous.holding_trading_days
                    if previous.holding_trading_days is not None
                    else sample.holding_trading_days
                ),
            )
    return tuple(orders.values())


def _average_return(samples: Sequence[TradeSample], quant: Decimal) -> Decimal | None:
    returns = [value for sample in samples if (value := sample.return_rate(quant)) is not None]
    return rate(sum(returns, ZERO), len(returns), quant)


def _average_holding_days(samples: Sequence[TradeSample]) -> Decimal | None:
    days = [sample.holding_trading_days for sample in samples if sample.holding_trading_days is not None]
    return rate(sum(days), len(days), CENT)


def _streaks(samples: Sequence[TradeSample]) -> tuple[int, int, int]:
    max_win = 0
    max_loss = 0
    current = 0
    for sample in samples:
        if sample.pnl > ZERO:
            current = max(0, current) + 1
            max_win = max(max_win, current)
        elif sample.pnl < ZERO:
            current = min(0, current) - 1
            max_loss = max(max_loss, -current)
        else:
            current = 0
    return max_win, max_loss, current


def trade_stats(
    samples: Sequence[TradeSample], *, rate_quant: Decimal = _RATE_QUANT, score_quant: Decimal = CENT
) -> TradeStats:
    """
    按输入顺序计算平仓绩效。胜率与收益率按 rate_quant 舍入，盈亏比和利润因子按 score_quant 舍入。
    盈亏比使用未舍入的均盈与均亏，金额展示精度为分。
    """
    wins = [sample for sample in samples if sample.pnl > ZERO]
    losses = [sample for sample in samples if sample.pnl < ZERO]
    gross_profit = sum((sample.pnl for sample in wins), ZERO)
    gross_loss = sum((sample.pnl for sample in losses), ZERO)
    realized_pnl = gross_profit + gross_loss
    profit_loss_ratio = rate(gross_profit * len(losses), -gross_loss * len(wins), score_quant)
    max_win, max_loss, current = _streaks(samples)
    return TradeStats(
        count=len(samples),
        win_count=len(wins),
        loss_count=len(losses),
        flat_count=len(samples) - len(wins) - len(losses),
        win_rate=rate(len(wins), len(samples), rate_quant),
        realized_pnl=realized_pnl,
        avg_pnl=rate(realized_pnl, len(samples), CENT),
        avg_return=_average_return(samples, rate_quant),
        profit_loss_ratio=profit_loss_ratio,
        profit_factor=rate(gross_profit, -gross_loss, score_quant),
        avg_win=rate(gross_profit, len(wins), CENT),
        avg_loss=rate(gross_loss, len(losses), CENT),
        avg_win_return=_average_return(wins, rate_quant),
        avg_loss_return=_average_return(losses, rate_quant),
        best_pnl=max((sample.pnl for sample in samples), default=None),
        worst_pnl=min((sample.pnl for sample in samples), default=None),
        max_win_streak=max_win,
        max_loss_streak=max_loss,
        current_streak=current,
        avg_holding_days=_average_holding_days(samples),
        avg_win_holding_days=_average_holding_days(wins),
        avg_loss_holding_days=_average_holding_days(losses),
    )


def fee_stats(fills: Iterable[FeeSample], samples: Sequence[TradeSample]) -> FeeStats:
    """
    按有成交的原单累计成交额判断最低佣金，费用侵蚀率以逐笔盈利平仓的净收益之和为分母。
    """
    orders: dict[str, FeeSample] = {}
    for fill in fills:
        if fill.amount <= ZERO:
            continue
        previous = orders.get(fill.order_id)
        if previous is None:
            orders[fill.order_id] = fill
        else:
            orders[fill.order_id] = replace(previous, amount=previous.amount + fill.amount, fee=previous.fee + fill.fee)
    total_fees = sum((order.fee for order in orders.values()), ZERO)
    turnover = sum((order.amount for order in orders.values()), ZERO)
    minimum_hits = sum(order.amount * order.commission_rate < order.minimum_commission for order in orders.values())
    gross_profit = sum((sample.pnl for sample in samples if sample.pnl > ZERO), ZERO)
    return FeeStats(
        total_fees=total_fees,
        total_turnover=turnover,
        fee_drag_ratio=rate(total_fees, gross_profit),
        fee_turnover_bps=basis_points(total_fees, turnover),
        min_commission_ratio=rate(minimum_hits, len(orders)),
    )


def execution_stats(orders: Iterable[ExecutionSample]) -> ExecutionStats:
    """
    每张原单只传入一次。按数量计算成交率，按原单计算有成交比例及等权平均完成率。
    """
    fully_filled = 0
    partial = 0
    unfilled = 0
    total_shares = 0
    filled_shares = 0
    completion_sum = ZERO
    completion_count = 0
    for order in orders:
        total_shares += order.shares
        filled_shares += order.filled_shares
        if order.shares > 0:
            completion_sum += Decimal(order.filled_shares) / order.shares
            completion_count += 1
        if order.filled_shares == 0:
            unfilled += 1
        elif order.filled_shares < order.shares:
            partial += 1
        else:
            fully_filled += 1
    any_filled = fully_filled + partial
    submitted = any_filled + unfilled
    return ExecutionStats(
        submitted_order_count=submitted,
        any_filled_order_count=any_filled,
        fully_filled_count=fully_filled,
        partial_count=partial,
        unfilled_count=unfilled,
        mean_completion_rate=rate(completion_sum, completion_count),
        fill_rate=rate(filled_shares, total_shares),
        order_fill_rate=rate(any_filled, submitted),
    )


_RETURN_BUCKET_SPECS: tuple[tuple[str, str, Decimal | None], ...] = (
    ("lt_-7", "<-7%", Decimal("-0.07")),
    ("-7_-3", "-7% ~ -3%", Decimal("-0.03")),
    ("-3_0", "-3% ~ 0%", ZERO),
    ("0_3", "0% ~ +3%", Decimal("0.03")),
    ("3_7", "+3% ~ +7%", Decimal("0.07")),
    ("gt_7", "≥+7%", None),
)

_HOLDING_BUCKET_SPECS = (
    ("d1", "当日或次日（0–1 日）"),
    ("d2_3", "短线（2–3 日）"),
    ("d4_5", "波段（4–5 日）"),
    ("d6p", "中线（>5 日）"),
)

SESSION_BUCKET_SPECS = (
    ("open_auction", "集合竞价（<09:30）"),
    ("open_30m", "开盘半小时（09:30–10:00）"),
    ("morning", "上午盘（10:00–11:30）"),
    ("afternoon", "下午盘（13:00–14:30）"),
    ("close_30m", "尾盘（≥14:30）"),
    ("unknown", "时段未知"),
)

_WEEKDAY_LABELS = (("mon", "周一"), ("tue", "周二"), ("wed", "周三"), ("thu", "周四"), ("fri", "周五"))


def session_key(ts: datetime | None) -> str:
    """
    按北京时间划分成交或提交时段，无时刻时归入未知。
    """
    if ts is None:
        return "unknown"
    local_t = ts.astimezone(BEIJING).time() if ts.tzinfo is not None else ts.time()
    if local_t < time(9, 30):
        return "open_auction"
    if local_t < time(10, 0):
        return "open_30m"
    if local_t < time(13, 0):
        return "morning"
    if local_t < time(14, 30):
        return "afternoon"
    return "close_30m"


def _holding_bucket_key(days: int) -> str:
    if days <= 1:
        return "d1"
    if days <= 3:
        return "d2_3"
    if days <= 5:
        return "d4_5"
    return "d6p"


def _summarize_bucket(key: str, label: str, items: Sequence[TradeSample]) -> OverviewBucketStat:
    stats = trade_stats(items)
    return OverviewBucketStat(
        key=key,
        label=label,
        count=stats.count,
        win_count=stats.win_count,
        loss_count=stats.loss_count,
        win_rate=stats.win_rate,
        total_pnl=stats.realized_pnl,
        avg_pnl=stats.avg_pnl,
        avg_return=stats.avg_return,
    )


def trade_distributions(samples: Sequence[TradeSample]) -> OverviewDistributions:
    """
    按收益率、持有交易日数、北京时间买入时段及买入星期分桶，月度盈亏由调用方结合账本补充。
    """
    returns: defaultdict[str, list[TradeSample]] = defaultdict(list)
    holdings: defaultdict[str, list[TradeSample]] = defaultdict(list)
    sessions: defaultdict[str, list[TradeSample]] = defaultdict(list)
    weekdays: defaultdict[str, list[TradeSample]] = defaultdict(list)
    for sample in samples:
        sample_return = sample.return_rate()
        if sample_return is not None:
            for key, _, upper in _RETURN_BUCKET_SPECS:
                if upper is None or sample_return < upper:
                    returns[key].append(sample)
                    break
        if sample.holding_trading_days is not None:
            holdings[_holding_bucket_key(sample.holding_trading_days)].append(sample)
        sessions[session_key(sample.buy_at)].append(sample)
        if sample.buy_date is not None and sample.buy_date.weekday() < 5:
            weekdays[_WEEKDAY_LABELS[sample.buy_date.weekday()][0]].append(sample)

    return OverviewDistributions(
        return_buckets=tuple(_summarize_bucket(key, label, returns[key]) for key, label, _ in _RETURN_BUCKET_SPECS),
        holding_days_buckets=tuple(
            _summarize_bucket(key, label, holdings[key]) for key, label in _HOLDING_BUCKET_SPECS
        ),
        session_buckets=tuple(
            _summarize_bucket(key, label, sessions[key])
            for key, label in SESSION_BUCKET_SPECS
            if key != "unknown" or sessions[key]
        ),
        weekday_buckets=tuple(_summarize_bucket(key, label, weekdays[key]) for key, label in _WEEKDAY_LABELS),
        monthly_pnl=(),
    )
