"""
沪深共用包内 XSHG 交易日；使用依赖声明的完整构造边界而非默认近二十年窗口。
"""

from datetime import date
from functools import cache
from typing import Literal

from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar

from contracts.workbench.common import Problem, Rejected


@cache
def _calendar() -> XSHGExchangeCalendar:
    return XSHGExchangeCalendar(start=XSHGExchangeCalendar.bound_min(), end=XSHGExchangeCalendar.bound_max())


class XshgCalendar:
    """
    本地按需初始化的日历读视图，不以周几或指数记录推断超界日期。
    """

    def trading_day(self, day: date) -> Literal["open", "closed", "unknown"]:
        """
        未覆盖的自然日为未知；不以最近的交易日代替。
        """
        cal = _calendar()
        if not cal.bound_min().date() <= day <= cal.bound_max().date():
            return "unknown"
        return "open" if day.isoformat() in cal.sessions else "closed"

    def held_days(self, bought: date, as_of: date) -> int:
        """
        区间左开右闭，停牌不扣除；超界拒绝，不能返回部分天数。
        """
        if as_of < bought:
            raise Rejected(Problem("invalid", "判定日早于买入日。"))
        if "unknown" in (self.trading_day(bought), self.trading_day(as_of)):
            raise Rejected(Problem("missing_input", "日期超出 XSHG 日历覆盖。"))
        sessions = _calendar().sessions
        return int(
            sessions.searchsorted(as_of.isoformat(), side="right")
            - sessions.searchsorted(bought.isoformat(), side="right")
        )
