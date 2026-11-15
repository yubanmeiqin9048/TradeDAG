"""
最小闭环所需的只读行情及逐项证据合同，后续行情能力按需扩展。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import Deadline, Exchange, Security


@dataclass(frozen=True)
class InputEvidence:
    """
    单项真实出处、适用日期、原始获取时刻和版本；缓存重读不得刷新。
    """

    source_id: str
    trading_date: date
    source_time: datetime
    fetched_at: datetime
    fetched_monotonic: float
    version: str
    valid: bool
    reason: str = ""


@dataclass(frozen=True)
class MarketSnapshot:
    """
    最小买入输入；价格以元、开盘涨幅以百分数计，缺值不等于零。
    """

    security: Security
    trading_date: date
    ask_price: Decimal | None
    opening_rise: Decimal | None
    evidence: tuple[InputEvidence, ...]
    valid: bool
    reason: str = ""


class Market(Protocol):
    """
    提供确认的当前交易日与标准输入，不把本地工作日规则当日历。
    """

    def is_trading_date(self, trading_date: date) -> bool:
        """
        仅对已确认的日期返回真，覆盖缺失时不得猜测。
        """
        ...

    def snapshot(self, security: Security, trading_date: date) -> MarketSnapshot:
        """
        返回指定证券日期的行情及有效性证据。
        """
        ...


class ResultStatus(StrEnum):
    """
    输入满足本次需求的程度；冲突通过数据项及问题明确表达。
    """

    AVAILABLE = "available"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


class DailyField(StrEnum):
    """
    不复权日线字段；价格金额为元、数量为股、涨幅为百分数。
    """

    OPEN = "open"
    HIGH = "high"
    LOW = "low"
    CLOSE = "close"
    PRECLOSE = "preclose"
    VOLUME = "volume"
    AMOUNT = "amount"
    CHANGE_PCT = "change_pct"
    TRADING = "trading"
    IS_ST = "is_st"


HISTORY_FIELDS = (
    DailyField.OPEN,
    DailyField.HIGH,
    DailyField.LOW,
    DailyField.CLOSE,
    DailyField.PRECLOSE,
    DailyField.VOLUME,
    DailyField.AMOUNT,
    DailyField.TRADING,
)


@dataclass(frozen=True)
class FieldEvidence:
    """
    逐字段原始证据；日线仅有原生日期时 source_time 为空，不伪造日内时刻。

    quantum 与 rounding 只表达有依据的源精度；空值表示不能宽松比较。
    version 标识一次不可变获取，sdk_version 标识固定解析合同。
    """

    source_id: str
    trading_date: date
    fetched_at: datetime
    fetched_monotonic: float
    version: str
    sdk_version: str
    source_time: datetime | None = None
    date_basis: str = "原生日期"
    quantum: Decimal | None = None
    rounding: str | None = None


@dataclass(frozen=True)
class FieldValue:
    """
    单字段标准值；冲突时 value 为空，同时保留双方原值与证据。
    """

    field: DailyField
    value: Decimal | bool | None
    evidence: tuple[FieldEvidence, ...] = ()
    reason: str = ""
    observations: tuple[Decimal | bool, ...] = ()


@dataclass(frozen=True)
class DailyBar:
    """
    指定证券日期的不复权日线，字段独立缺失或冲突，不改写原记录。
    """

    security: Security
    trading_date: date
    fields: tuple[FieldValue, ...]

    def get(self, field: DailyField) -> FieldValue:
        """
        未取得的字段返回明确缺口，不补零。
        """
        return next((item for item in self.fields if item.field == field), FieldValue(field, None, reason="缺字段"))


@dataclass(frozen=True)
class MarketIssue:
    """
    脱敏的来源失败、非法记录、缺口或冲突，补充成功后仍保留。
    """

    code: str
    source_id: str
    reason: str
    trading_date: date | None = None
    field: DailyField | None = None


@dataclass(frozen=True)
class CalendarRequest:
    """
    闭区间自然日请求；exchange 为消费市场，不表示取得该所独立日历。
    """

    exchange: Exchange
    start: date
    end: date


@dataclass(frozen=True)
class CalendarDay:
    """
    显式交易或休市事实；未确认及冲突均为 None，不能当作休市。
    """

    trading_date: date
    is_trading_day: bool | None
    evidence: tuple[FieldEvidence, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class CalendarResult:
    """
    上交所来源的共用 A 股日历；coverage 只含已确认日期，非三所独立验收。
    """

    request: CalendarRequest
    days: tuple[CalendarDay, ...]
    status: ResultStatus
    issues: tuple[MarketIssue, ...] = ()
    calendar_basis: str = "上交所来源共用 A 股日历；实际市场适用性待独立验收"

    @property
    def coverage(self) -> tuple[date, ...]:
        """
        返回实际确认的日期，不以首尾日期推定中间覆盖。
        """
        return tuple(day.trading_date for day in self.days if day.is_trading_day is not None)


@dataclass(frozen=True)
class HistoryRequest:
    """
    按市场交易日取窗口；calendar_start 为日历证明下界，缺日不往前凑。

    as_of 为计算日期，截止日同时受当前北京昨日、as_of 昨日和 end 限制。
    """

    security: Security
    as_of: date
    window: int
    calendar_start: date
    fields: tuple[DailyField, ...] = HISTORY_FIELDS
    end: date | None = None


@dataclass(frozen=True)
class HistoryResult:
    """
    只读历史窗口；停牌事实保留但所需窗口含停牌时不满足计算需求。
    """

    request: HistoryRequest
    cutoff: date
    expected_dates: tuple[date, ...]
    bars: tuple[DailyBar, ...]
    calendar: CalendarResult
    status: ResultStatus
    issues: tuple[MarketIssue, ...] = ()


class HistoricalMarket(Protocol):
    """
    历史与日历消费合同；实时和开盘能力由后续票扩展。
    """

    def history(self, request: HistoryRequest, deadline: Deadline, *, refresh: bool = False) -> HistoryResult:
        """
        返回所需窗口、实际数据和逐项缺口；refresh 产生新版本。
        """
        ...

    def calendar(self, request: CalendarRequest, deadline: Deadline, *, refresh: bool = False) -> CalendarResult:
        """
        每日刷新，最长二十四小时复用原始证据；已知冲突持续保留。
        """
        ...
