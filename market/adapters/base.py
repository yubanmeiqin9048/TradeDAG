"""
行情模块内部标准化来源边界；SDK 对象和原始字典不越过此边界。
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from contracts.common import Deadline, Security
from contracts.market import CalendarDay, DailyBar, MarketIssue, OrderBook, QuoteValue


@dataclass(frozen=True)
class SourceHistory:
    """
    已标准化日线和来源问题；失败与合法空结果分开表达。
    """

    bars: tuple[DailyBar, ...] = ()
    issues: tuple[MarketIssue, ...] = ()


@dataclass(frozen=True)
class SourceCalendar:
    """
    实际取得的日期状态；无行不代表休市。
    """

    days: tuple[CalendarDay, ...] = ()
    issues: tuple[MarketIssue, ...] = ()


class HistorySource(Protocol):
    """
    适配器接受同一个绝对截止时间，不自行重置补源预算。
    """

    source_id: str

    def history(self, security: Security, start: date, end: date, deadline: Deadline) -> SourceHistory:
        """
        返回闭区间内不复权日线，含非法和失败证据。
        """
        ...

    def calendar(self, start: date, end: date, deadline: Deadline) -> SourceCalendar:
        """
        返回本来源可证明的日期，指数来源仅证明存在日期。
        """
        ...

    def close(self, deadline: Deadline) -> bool:
        """
        实际关闭完成才返回真。
        """
        ...


@dataclass(frozen=True)
class SourceQuote:
    """
    逐响应的字段与盘口；原始值不代表日期或实时有效性已经确认。
    """

    fields: tuple[QuoteValue, ...] = ()
    book: OrderBook | None = None
    issues: tuple[MarketIssue, ...] = ()


@dataclass(frozen=True)
class SourceMoment:
    """
    已实际验证的逐证券时刻解码结果；默认全空，不能从请求日期或获取墙钟推导。
    """

    trading_date: date | None = None
    source_time: datetime | None = None
    date_basis: str = "日期推导待实际验证"
    phase: str | None = None
    opening_formed: bool = False


class MomentResolver(Protocol):
    """
    SDK 内部的逐响应解码边界；装配只能注入已实际验证的路径，默认没有已验路径。
    """

    def __call__(self, endpoint: str, security: Security, raw: Any) -> SourceMoment:
        """
        按具体响应提供原生或已验推导证据，不能借其他来源日期为本源背书。
        """
        ...


class MarketSource(HistorySource, Protocol):
    """
    同一主来源同时提供历史、日历和实时响应，消费者不另行选源。
    """

    def quote(self, security: Security, depth: int, status: bool, deadline: Deadline) -> SourceQuote:
        """
        价格、深度及状态响应共用一个截止时间。
        """
        ...
