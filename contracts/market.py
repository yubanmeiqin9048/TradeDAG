"""
统一行情的只读历史、日历、实时与固定开盘合同，逐项保留原始证据。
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
    quote_result: "QuoteResult | None" = None
    opening_result: "OpeningResult | None" = None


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


class CalendarDayStatus(StrEnum):
    """
    稳定的日历冲突标识；NORMAL 仍可因覆盖不足而未确认，原因文案仅供展示。
    """

    NORMAL = "normal"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class CalendarDay:
    """
    显式交易或休市事实；未确认及冲突均为 None，不能当作休市。
    """

    trading_date: date
    is_trading_day: bool | None
    evidence: tuple[FieldEvidence, ...] = ()
    reason: str = ""
    status: CalendarDayStatus = CalendarDayStatus.NORMAL


@dataclass(frozen=True)
class CalendarResult:
    """
    上交所来源的共用 A 股日历；coverage 只含已确认日期，非三所独立验证。
    """

    request: CalendarRequest
    days: tuple[CalendarDay, ...]
    status: ResultStatus
    issues: tuple[MarketIssue, ...] = ()
    calendar_basis: str = "上交所来源共用 A 股日历；实际市场适用性待独立验证"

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
    历史与日历消费能力，亦由统一行情实现提供。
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


class CalendarRecovery(Protocol):
    """
    明确恢复日历冲突的独立能力，普通行情查询不取得恢复权限。
    """

    def reconcile_calendars(
        self, requests: tuple[CalendarRequest, ...], deadline: Deadline
    ) -> tuple[CalendarResult, ...]:
        """
        显式重取全部指定覆盖，原始来源一致且完整后才解除已知日历冲突。
        """
        ...


class QuoteField(StrEnum):
    """
    实时字段；价格金额为元、数量为股，TRADING 只表示本次取得的交易状态。
    """

    LAST = "last"
    OPEN = "open"
    PRECLOSE = "preclose"
    HIGH = "high"
    LOW = "low"
    VOLUME = "volume"
    AMOUNT = "amount"
    TRADING = "trading"


@dataclass(frozen=True)
class QuoteEvidence:
    """
    单个响应的原始证据；未知逐股日期、源时刻和阶段保持空，不能用获取时刻替代。

    date_basis 记录原生日期或已验证推导路径；opening_formed 仅用于已形成的实际开盘。
    """

    source_id: str
    trading_date: date | None
    source_time: datetime | None
    fetched_at: datetime
    fetched_monotonic: float
    version: str
    sdk_version: str
    date_basis: str = "日期推导待实际验证"
    phase: str | None = None
    opening_formed: bool = False
    quantum: Decimal | None = None
    rounding: str | None = None


@dataclass(frozen=True)
class QuoteValue:
    """
    可展示原值与可消费性分开表达；冲突保留原值，不能按优先来源静默选择。
    """

    field: QuoteField
    value: Decimal | bool | None
    evidence: tuple[QuoteEvidence, ...] = ()
    usable: bool = False
    reason: str = ""
    observations: tuple[Decimal | bool, ...] = ()


@dataclass(frozen=True)
class BookLevel:
    """
    实际返回的档位；明确零价零量才为无挂单，未返回的档位不产生记录。
    """

    rank: int
    price: Decimal | None
    quantity: Decimal
    no_order: bool = False


@dataclass(frozen=True)
class OrderBook:
    """
    独立盘口响应及实际两侧覆盖；不以请求成功推定五档齐全或同价源同时采样。
    """

    requested_depth: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    evidence: tuple[QuoteEvidence, ...]
    usable: bool = False
    reason: str = ""

    @property
    def missing_bids(self) -> tuple[int, ...]:
        """
        返回未取得的买档，不将明确无挂单算成缺档。
        """
        return tuple(rank for rank in range(1, self.requested_depth + 1) if rank not in {x.rank for x in self.bids})

    @property
    def missing_asks(self) -> tuple[int, ...]:
        """
        返回未取得的卖档。
        """
        return tuple(rank for rank in range(1, self.requested_depth + 1) if rank not in {x.rank for x in self.asks})


@dataclass(frozen=True)
class QuoteRequest:
    """
    指定本次交易日及实际字段需求；depth 为零表示不请求盘口，最大五档。
    """

    security: Security
    trading_date: date
    fields: tuple[QuoteField, ...] = (QuoteField.LAST,)
    depth: int = 0


@dataclass(frozen=True)
class QuoteResult:
    """
    实时结果按本次字段及盘口需求判断完整性，局部失败不丢弃可用字段。
    """

    request: QuoteRequest
    fields: tuple[QuoteValue, ...]
    book: OrderBook | None
    status: ResultStatus
    issues: tuple[MarketIssue, ...] = ()

    def get(self, field: QuoteField) -> QuoteValue:
        """
        未取得的字段明确不可用。
        """
        return next((item for item in self.fields if item.field == field), QuoteValue(field, None, reason="缺字段"))


@dataclass(frozen=True)
class OpeningRequest:
    """
    同证券同日的实际开盘与有效昨收请求；不读取选股附带报价。
    """

    security: Security
    trading_date: date


@dataclass(frozen=True)
class OpeningResult:
    """
    固定开盘百分数及共同不可变版本；不套实时五秒，修订必须发布新版本并重验。
    """

    request: OpeningRequest
    opening: QuoteValue
    preclose: QuoteValue
    percent: Decimal | None
    version: str
    status: ResultStatus
    issues: tuple[MarketIssue, ...] = ()

    @property
    def evidence(self) -> tuple[QuoteEvidence, ...]:
        """
        保留组成字段的全部证据，混合来源不改写为单一来源。
        """
        return self.opening.evidence + self.preclose.evidence


class UnifiedMarket(Market, HistoricalMarket, Protocol):
    """
    因子与规则共用的唯一行情消费者能力；预算为同一单调时钟的绝对截止点。
    """

    def quote(self, request: QuoteRequest, deadline: Deadline, *, refresh: bool = False) -> QuoteResult:
        """
        返回实时字段及独立盘口证据；缓存重读仍检查三路年龄与交易阶段。
        """
        ...

    def opening(self, request: OpeningRequest, deadline: Deadline, *, refresh: bool = False) -> OpeningResult:
        """
        返回同日固定开盘指标，供因子与排序共同复用。
        """
        ...


class PhaseResolver(Protocol):
    """
    由市场规则装配提供的只读阶段判断，不在行情中实现交易时段算法。
    """

    def phase(self, security: Security, at: datetime) -> str | None:
        """
        未确认适用规则时返回空；源时刻与当前时刻必须属于同一确认阶段。
        """
        ...


@dataclass(frozen=True)
class MarketCacheRecords:
    """
    独立持久缓存的纯合同记录；日历事实包含跨请求的已确认日期及持续冲突。
    """

    calendars: tuple[CalendarResult, ...] = ()
    calendar_days: tuple[CalendarDay, ...] = ()
    histories: tuple[HistoryResult, ...] = ()
    history_conflicts: tuple[DailyBar, ...] = ()


class MarketCacheReader(Protocol):
    """
    读取已提交的行情缓存，不返回连接、ORM 或序列化格式。
    """

    def read_market_cache(self) -> MarketCacheRecords:
        """
        保留原获取时刻、来源版本、请求和实际覆盖，不能重打时间戳。
        """
        ...


class MarketCacheWriter(Protocol):
    """
    行情可独立提交；失败或提交无法确认时抛出 StorageUnavailable。
    """

    def put_calendar_cache(self, result: CalendarResult) -> None:
        """
        保存请求结果与已观察日期；冲突不得被后续正常刷新删除。
        """
        ...

    def reconcile_calendar_cache(self, results: tuple[CalendarResult, ...]) -> None:
        """
        仅显式完整核对后原子替换日历冲突；普通刷新不得调用。
        """
        ...

    def put_history_cache(self, result: HistoryResult) -> None:
        """
        以不复权请求、截止日及实际覆盖保存历史；新版本不改已交付合同值。
        """
        ...


class BaoStockQuota(Protocol):
    """
    BaoStock 每北京时间自然日最多五万次请求，失败请求不退还占用。
    """

    def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool:
        """
        发起请求前原子持久占用；超额返回假且不增加，提交失败抛 StorageUnavailable。
        """
        ...
