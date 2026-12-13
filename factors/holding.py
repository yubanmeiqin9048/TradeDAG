"""
为试算和工作流准备持仓期间的同口径日线高点。
"""

from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

from contracts.common import Problem, Rejected
from contracts.data import InputSpec, MarketData, Stamp
from contracts.formulas import PositionContext


def holding_peak(
    market: MarketData, position: PositionContext, now: datetime, deadline: datetime
) -> tuple[PositionContext, Stamp]:
    """
    从最早剩余批次买入日到当前交易日逐日核验，不复权以便与实时报价比较。
    """
    zone = ZoneInfo("Asia/Shanghai")
    today = now.astimezone(zone).date()
    start = position.earliest_buy_date
    count = market.held_days(start, today) + 1
    days = market.previous_trading_days(today, count)
    spec = InputSpec("day", "none", True, count)
    history = market.history(position.position.security, spec, now, deadline)
    dates = tuple(bar.start.astimezone(zone).date() for bar in history.bars)
    highs = [bar.high for bar in history.bars if bar.high is not None and bar.high.is_finite() and bar.high > 0]
    if (
        not days
        or days[0] != start
        or dates != days
        or history.spec != spec
        or len(highs) != count
        or any(not bar.complete and not bar.start <= now < bar.end for bar in history.bars)
    ):
        raise Rejected(Problem("missing_input", "持仓期间日线高点不完整。", subject=position.position))
    return replace(position, holding_high=max(highs)), history.stamp
