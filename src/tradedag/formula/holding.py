from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from itertools import pairwise
from zoneinfo import ZoneInfo

from tradedag_sdk.data import History, InputSpec, Stamp
from tradedag_sdk.types import Problem, Rejected, Security

from tradedag.market.models import MarketData

from .models import PositionContext


def holding_peak(
    market: MarketData,
    position: PositionContext,
    now: datetime,
    deadline: datetime,
    *,
    history_loader: Callable[[Security, InputSpec, datetime, datetime], History] | None = None,
) -> tuple[PositionContext, Stamp]:
    """
    从最早剩余批次买入日到当前交易日核验前复权日线高点，使高点与当日现价处于同一复权口径。
    """
    zone = ZoneInfo("Asia/Shanghai")
    today = now.astimezone(zone).date()
    start = position.earliest_buy_date
    count = market.held_days(start, today) + 1
    days = market.previous_trading_days(today, count)
    spec = InputSpec("day", "forward", True, count)
    load_history = history_loader or market.history
    history = load_history(position.position.security, spec, now, deadline)
    all_dates = tuple(bar.start.astimezone(zone).date() for bar in history.bars)
    if (
        not days
        or days[0] != start
        or history.spec != spec
        or not all_dates
        or len(history.bars) > count
        or any(day > today for day in all_dates)
        or any(left >= right for left, right in pairwise(all_dates))
        or any(not bar.complete and not bar.start <= now < bar.end for bar in history.bars)
    ):
        raise Rejected(Problem("missing_input", "持仓期间日线高点不完整。", subject=position.position))
    day_set = frozenset(days)
    in_range = tuple(bar for bar, day in zip(history.bars, all_dates, strict=True) if day >= start)
    dates = tuple(day for day in all_dates if day >= start)
    highs = [bar.high for bar in in_range if bar.high is not None and bar.high.is_finite() and bar.high > 0]
    if not dates or any(day not in day_set for day in dates) or len(highs) != len(dates):
        raise Rejected(Problem("missing_input", "持仓期间日线高点不完整。", subject=position.position))
    return replace(position, holding_high=max(highs)), history.stamp
