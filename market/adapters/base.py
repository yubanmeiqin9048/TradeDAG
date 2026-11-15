"""
行情模块内部标准化来源边界；SDK 对象和原始字典不越过此边界。
"""

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from contracts.common import Deadline, Security
from contracts.market import CalendarDay, DailyBar, MarketIssue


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
