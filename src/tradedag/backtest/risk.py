from __future__ import annotations

import math
from bisect import bisect_right
from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby
from typing import TYPE_CHECKING, Annotated

from pydantic import ConfigDict, Field, with_config
from tradedag_sdk.types import Rejected

from tradedag.kernel.calendar import XshgCalendar
from tradedag.trading.analytics.drawdown import DrawdownTracker
from tradedag.trading.analytics.trades import rate

if TYPE_CHECKING:
    from tradedag.backtest.models import BacktestDailySnapshot, BacktestEquityPoint

_RATIO_QUANT = Decimal("0.000001")
_SCORE_QUANT = Decimal("0.0001")
_ROLLING_DAYS = 60
_ROLLING_SHORT_DAYS = 20


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDrawdown:
    """
    一段从首次跌破峰值到重新达到峰值的回撤，深度和损失均以谷底为准。
    """

    peak_date: Annotated[date, Field(description="回撤前最后一次达到峰值的交易日，初始本金峰值标在回测首日")]
    initial_peak: Annotated[bool, Field(description="峰值是否为首个交易日开始前的初始本金")]
    start_date: Annotated[date, Field(description="首次低于峰值的交易日，计入峰谷损失的起点")]
    trough_date: Annotated[date, Field(description="首次达到本段最低总资产的交易日")]
    recovery_date: Annotated[date | None, Field(description="首次重新达到或超过峰值的交易日，当前未修复时为空")]
    depth: Annotated[Decimal, Field(ge=0, description="峰谷损失占峰值总资产的比例")]
    loss_amount: Annotated[Decimal, Field(ge=0, description="峰值总资产减谷底总资产（元）")]
    underwater_days: Annotated[int, Field(ge=1, description="连续低于峰值的交易日数，含首个亏损日，不含修复日")]
    is_longest: Annotated[bool, Field(description="是否为水下交易日数最长的一段，并列时标记最早的一段")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestPeriodReturn:
    """
    自然月或自然年内实际覆盖的收益。首期以初始本金和基准净值 1 起算，此后以期初前一交易日收盘值起算。
    """

    start_date: Annotated[date, Field(description="本期首个实际覆盖的交易日（含）")]
    end_date: Annotated[date, Field(description="本期末个实际覆盖的交易日（含）")]
    trading_days: Annotated[int, Field(ge=1, description="本期实际覆盖的交易日数")]
    partial: Annotated[bool, Field(description="本期未覆盖全部交易日或交易日历无法确认覆盖完整性")]
    pnl: Annotated[Decimal, Field(description="本期总资产变动盈亏（元）")]
    return_rate: Annotated[Decimal, Field(description="本期总资产收益率比例")]
    benchmark_return: Annotated[Decimal | None, Field(description="本期基准收益率比例，基准不可用时为空")]
    excess_return: Annotated[Decimal | None, Field(description="本期收益率减同期基准收益率，基准不可用时为空")]
    fees: Annotated[Decimal, Field(ge=0, description="本期实际覆盖交易日的交易费用合计（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestRollingRisk:
    """
    截至当日（含）的完整滚动交易日窗口。
    """

    trading_date: Annotated[date, Field(description="窗口末个交易日")]
    return_rate: Annotated[Decimal, Field(description="窗口内累计收益率比例")]
    annualized_volatility: Annotated[Decimal, Field(ge=0, description="窗口内日收益率样本标准差乘以 √250")]
    sharpe_ratio: Annotated[
        Decimal | None,
        Field(description="窗口内日收益率夏普比率（无风险利率 0%，样本标准差 × √250）；标准差为 0 时为空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestRisk:
    """
    组合汇总或单个回测单元基于逐日总资产计算的收益与风险，比例均以 1 表示 100%。
    """

    drawdowns: Annotated[
        tuple[BacktestDrawdown, ...],
        Field(description="按深度降序选取的最深五段，依次补入尚未列出的最长段和当前未修复段"),
    ]
    monthly_returns: Annotated[tuple[BacktestPeriodReturn, ...], Field(description="按月份升序排列的月度收益")]
    yearly_returns: Annotated[tuple[BacktestPeriodReturn, ...], Field(description="按年份升序排列的年度收益")]
    complete_months: Annotated[int, Field(ge=0, description="覆盖全部交易日并已收盘的月份数")]
    positive_months: Annotated[int, Field(ge=0, description="总资产增加的完整月份数")]
    monthly_win_rate: Annotated[Decimal | None, Field(description="完整月份中盈利月份的占比，无完整月份时为空")]
    worst_month: Annotated[BacktestPeriodReturn | None, Field(description="收益率最低的完整月份，并列取最早月份")]
    rolling: Annotated[tuple[BacktestRollingRisk, ...], Field(description="按交易日升序排列的完整 60 日滚动窗口")]
    annualized_volatility: Annotated[
        Decimal | None, Field(ge=0, description="已收盘日收益率样本标准差乘以 √250，少于两个完整交易日时为空")
    ]
    worst_day_date: Annotated[
        date | None, Field(description="收益率最低的完整交易日，并列取最早一天，无完整交易日时为空")
    ]
    worst_day_return: Annotated[Decimal | None, Field(description="最差完整交易日的收益率比例，无完整交易日时为空")]
    worst_day_pnl: Annotated[
        Decimal | None, Field(description="最差完整交易日的总资产变动盈亏（元），无完整交易日时为空")
    ]
    rolling_short: Annotated[
        tuple[BacktestRollingRisk, ...],
        Field(description="按交易日升序排列的完整 20 日滚动窗口"),
    ] = ()
    downside_volatility: Annotated[
        Decimal | None,
        Field(ge=0, description="已收盘日收益率对零目标的下行偏差乘以 √250，少于两个完整交易日时为空"),
    ] = None


def _ratio(value: Decimal) -> Decimal:
    return value.quantize(_RATIO_QUANT, rounding=ROUND_HALF_UP)


def compute_drawdown_episodes(
    snapshots: Sequence[BacktestDailySnapshot], initial_capital: Decimal
) -> tuple[list[Decimal], Decimal, tuple[BacktestDrawdown, ...]]:
    """
    返回逐日非正回撤、供卡玛比率使用的未舍入最大回撤深度，以及按未舍入深度选出的主要回撤区间。
    """
    if initial_capital <= 0:
        return [Decimal(0)] * len(snapshots), Decimal(0), ()

    tracker = DrawdownTracker(initial_capital)
    points: list[Decimal] = []
    episodes: list[BacktestDrawdown] = []
    for snapshot in snapshots:
        day = snapshot.trading_date
        loss = tracker.observe(day, snapshot.total_equity)
        depth = loss / tracker.peak
        points.append(_ratio(-depth))
        if not loss:
            if episodes and episodes[-1].recovery_date is None:
                episodes[-1] = replace(episodes[-1], recovery_date=day)
        elif tracker.underwater_days == 1:
            episodes.append(
                BacktestDrawdown(
                    peak_date=tracker.peak_date or day,
                    initial_peak=tracker.peak_date is None,
                    start_date=day,
                    trough_date=day,
                    recovery_date=None,
                    depth=depth,
                    loss_amount=loss,
                    underwater_days=1,
                    is_longest=False,
                )
            )
        else:
            current = episodes[-1]
            deeper = loss > current.loss_amount
            episodes[-1] = replace(
                current,
                trough_date=day if deeper else current.trough_date,
                depth=depth if deeper else current.depth,
                loss_amount=max(loss, current.loss_amount),
                underwater_days=tracker.underwater_days,
            )

    if not episodes:
        return points, Decimal(0), ()
    longest = max(episodes, key=lambda episode: episode.underwater_days)
    selected = sorted(episodes, key=lambda episode: episode.depth, reverse=True)[:5]
    if longest not in selected:
        selected.append(longest)
    if episodes[-1].recovery_date is None and episodes[-1] not in selected:
        selected.append(episodes[-1])
    drawdowns = tuple(replace(item, depth=_ratio(item.depth), is_longest=item is longest) for item in selected)
    return points, selected[0].depth, drawdowns


def _partial_period(start: date, end: date, days: tuple[date, ...]) -> bool:
    try:
        sessions = XshgCalendar().previous_trading_days(end, len(days) + 1)
    except Rejected:
        return True
    return sessions[0] >= start or sessions[1:] != days


def _return_rate(equity: Decimal, base: Decimal) -> Decimal:
    return equity / base - 1 if base > 0 else Decimal(0)


def _period_returns(
    curve: Sequence[BacktestEquityPoint], initial_capital: Decimal, complete_through: date, *, yearly: bool
) -> tuple[BacktestPeriodReturn, ...]:
    def period_start(point: BacktestEquityPoint) -> date:
        day = point.trading_date
        return date(day.year, 1 if yearly else day.month, 1)

    periods: list[BacktestPeriodReturn] = []
    base_equity = initial_capital
    base_benchmark: Decimal | None = Decimal(1)
    for start, group in groupby(curve, key=period_start):
        points = tuple(group)
        days = tuple(point.trading_date for point in points)
        end = date(start.year, 12, 31) if yearly else start.replace(day=monthrange(start.year, start.month)[1])
        last = points[-1]
        period_return = _return_rate(last.total_equity, base_equity)
        benchmark = None
        if base_benchmark is not None and base_benchmark > 0 and last.benchmark_nav is not None:
            benchmark = last.benchmark_nav / base_benchmark - 1
        periods.append(
            BacktestPeriodReturn(
                start_date=days[0],
                end_date=days[-1],
                trading_days=len(days),
                partial=days[-1] > complete_through or _partial_period(start, end, days),
                pnl=last.total_equity - base_equity,
                return_rate=_ratio(period_return),
                benchmark_return=_ratio(benchmark) if benchmark is not None else None,
                excess_return=_ratio(period_return - benchmark) if benchmark is not None else None,
                fees=sum((point.fee_amount for point in points), Decimal("0.00")),
            )
        )
        base_equity = last.total_equity
        base_benchmark = last.benchmark_nav
    return tuple(periods)


def _annualized_volatility(returns: Sequence[float], trading_days_per_year: int) -> Decimal:
    mean = sum(returns) / len(returns)
    variance = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    return _ratio(Decimal(str(math.sqrt(variance * trading_days_per_year))))


def _downside_volatility(returns: Sequence[float], trading_days_per_year: int) -> Decimal:
    downside_sq = sum(min(value, 0.0) ** 2 for value in returns) / len(returns)
    return _ratio(Decimal(str(math.sqrt(downside_sq * trading_days_per_year))))


def _rolling_sharpe(returns: Sequence[float], trading_days_per_year: int) -> Decimal | None:
    count = len(returns)
    if count < 2:
        return None
    mean = sum(returns) / count
    variance = sum((value - mean) ** 2 for value in returns) / (count - 1)
    std = math.sqrt(variance) if variance > 0.0 else 0.0
    if std <= 1e-15:
        return None
    sharpe = (mean / std) * math.sqrt(trading_days_per_year)
    if not math.isfinite(sharpe):
        return None
    return Decimal(str(sharpe)).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)


def _rolling_windows(
    curve: Sequence[BacktestEquityPoint],
    initial_capital: Decimal,
    daily_returns: Sequence[float],
    closed_count: int,
    window_days: int,
    trading_days_per_year: int,
) -> tuple[BacktestRollingRisk, ...]:
    windows: list[BacktestRollingRisk] = []
    for end in range(window_days, closed_count + 1):
        last = curve[end - 1]
        start = end - window_days
        base = curve[start - 1].total_equity if start else initial_capital
        window_returns = daily_returns[start:end]
        windows.append(
            BacktestRollingRisk(
                trading_date=last.trading_date,
                return_rate=_ratio(_return_rate(last.total_equity, base)),
                annualized_volatility=_annualized_volatility(window_returns, trading_days_per_year),
                sharpe_ratio=_rolling_sharpe(window_returns, trading_days_per_year),
            )
        )
    return tuple(windows)


def compute_risk(
    *,
    curve: Sequence[BacktestEquityPoint],
    complete_through: date,
    initial_capital: Decimal,
    daily_returns: Sequence[float],
    drawdowns: tuple[BacktestDrawdown, ...],
    trading_days_per_year: int,
) -> BacktestRisk:
    """
    使用与夏普比率一致的逐日未舍入收益率序列，计算全期和滚动窗口风险。
    """
    monthly = _period_returns(curve, initial_capital, complete_through, yearly=False)
    complete_months = [month for month in monthly if not month.partial]
    positive_months = sum(month.pnl > 0 for month in complete_months)
    closed_count = bisect_right(curve, complete_through, key=lambda point: point.trading_date)
    closed_returns = daily_returns[:closed_count]
    worst_index = min(range(closed_count), key=closed_returns.__getitem__, default=None)
    worst = curve[worst_index] if worst_index is not None else None
    return BacktestRisk(
        drawdowns=drawdowns,
        monthly_returns=monthly,
        complete_months=len(complete_months),
        positive_months=positive_months,
        monthly_win_rate=rate(positive_months, len(complete_months), _RATIO_QUANT),
        worst_month=min(complete_months, key=lambda month: month.return_rate, default=None),
        yearly_returns=_period_returns(curve, initial_capital, complete_through, yearly=True),
        rolling=_rolling_windows(
            curve, initial_capital, daily_returns, closed_count, _ROLLING_DAYS, trading_days_per_year
        ),
        annualized_volatility=(
            _annualized_volatility(closed_returns, trading_days_per_year) if closed_count >= 2 else None
        ),
        worst_day_date=worst.trading_date if worst else None,
        worst_day_return=_ratio(Decimal(str(daily_returns[worst_index]))) if worst_index is not None else None,
        worst_day_pnl=worst.daily_pnl if worst else None,
        rolling_short=_rolling_windows(
            curve, initial_capital, daily_returns, closed_count, _ROLLING_SHORT_DAYS, trading_days_per_year
        ),
        downside_volatility=(
            _downside_volatility(closed_returns, trading_days_per_year) if closed_count >= 2 else None
        ),
    )
