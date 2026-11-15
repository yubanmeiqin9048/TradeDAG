"""
一轮只读输入关联；因子与排序共用完整开盘版本，发送重验使用新的输入轮。
"""

from datetime import date

from contracts.common import Deadline, Security
from contracts.market import (
    CalendarRequest,
    CalendarResult,
    HistoryRequest,
    HistoryResult,
    MarketSnapshot,
    OpeningRequest,
    OpeningResult,
    QuoteRequest,
    QuoteResult,
    UnifiedMarket,
)


class InputMarket:
    """
    同轮开盘只获取一次；不改写行情原始证据或获取时间。
    """

    def __init__(self, market: UnifiedMarket, *, refresh: bool = False) -> None:
        self._market = market
        self._refresh = refresh
        self._openings: dict[OpeningRequest, OpeningResult] = {}

    def is_trading_date(self, trading_date: date) -> bool:
        """
        转交统一行情的确认日历。
        """
        return self._market.is_trading_date(trading_date)

    def snapshot(self, security: Security, trading_date: date) -> MarketSnapshot:
        """
        转交最小展示视图，不用于交易准入。
        """
        return self._market.snapshot(security, trading_date)

    def quote(self, request: QuoteRequest, deadline: Deadline, *, refresh: bool = False) -> QuoteResult:
        """
        交易报价总是按调用方指定的刷新取得。
        """
        return self._market.quote(request, deadline, refresh=refresh or self._refresh)

    def opening(self, request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        """
        同轮因子与排序得到同一不可变对象，下一轮可请求重新核验。
        """
        if request not in self._openings:
            self._openings[request] = self._market.opening(request, deadline, refresh=refresh or self._refresh)
        return self._openings[request]

    def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
        """
        重验相关因子时重新取得其历史输入。
        """
        return self._market.history(request, deadline, refresh=refresh or self._refresh)

    def calendar(self, request: CalendarRequest, deadline: Deadline, *, refresh: bool = False) -> CalendarResult:
        """
        转交确认日历，保留覆盖和原始时间。
        """
        return self._market.calendar(request, deadline, refresh=refresh or self._refresh)
