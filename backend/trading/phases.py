"""
北京时间普通股票发送阶段；允许发送不代表交易所即时受理。
"""

from dataclasses import dataclass
from datetime import datetime

from trading.market_data import SHANGHAI


@dataclass(frozen=True)
class TradingPhase:
    name: str
    can_send: bool
    can_cancel: bool
    pricing: str | None


def trading_phase(now: datetime) -> TradingPhase:
    time = now.astimezone(SHANGHAI).strftime("%H:%M:%S")
    if "09:15:00" <= time < "09:25:00":
        return TradingPhase("opening_auction", True, time < "09:20:00", "auction")
    if "09:25:00" <= time < "09:30:00":
        return TradingPhase("opening_gap", True, True, None)
    if "09:30:00" <= time < "11:30:00":
        return TradingPhase("morning", True, True, "continuous")
    if "11:30:00" <= time < "13:00:00":
        return TradingPhase("lunch", True, True, None)
    if "13:00:00" <= time < "14:57:00":
        return TradingPhase("afternoon", True, True, "continuous")
    if "14:57:00" <= time < "15:00:00":
        return TradingPhase("closing_auction", True, False, "auction")
    return TradingPhase("closed", False, False, None)
