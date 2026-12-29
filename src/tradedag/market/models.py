from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from threading import Lock
from typing import Annotated, Literal, Protocol

from pydantic import Field
from tradedag_sdk.data import (
    AuctionResult,
    AuctionSession,
    Bar,
    BookLevel,
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDayFacts,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    HistoricalTradeKind,
    HistoricalTrades,
    HistoricalTradeSide,
    HistoricalTradeTick,
    HistoricalTradeTimePrecision,
    History,
    InputSpec,
    LimitBasis,
    LimitEvent,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.types import Problem, Security

from tradedag.kernel.rules import (
    AUCTION_COLLECT_DELAY,
    auction_at,
    auction_collect_at,
    continuous_session_start,
)
from tradedag.kernel.types import Form


@dataclass(frozen=True)
class MarketDemand:
    """
    未完成委托的证券及生效时点。session 为空表示连续竞价，否则只请求该场最终成交。
    """

    security: Security
    effective_at: datetime
    session: AuctionSession | None = None


@dataclass(frozen=True)
class MarketUpdate:
    """
    宿主对一次行情采集的判断。仅 new 可提供新流动性，时间和价格取自独立盘口或最终竞价。
    """

    security: Annotated[Security, Field(description="证券身份")]
    observed_at: Annotated[datetime, Field(description="宿主本次判断时刻")]
    status: Annotated[Literal["new", "duplicate", "unavailable"], Field(description="新更新、重复或不可用")]
    update_id: Annotated[str | None, Field(description="同一市场更新的稳定标识")]
    stamp: Annotated[Stamp | None, Field(description="盘口或竞价采集依据")]
    bids: Annotated[tuple[BookLevel, ...], Field(description="买一至买五，数量为股")] = ()
    asks: Annotated[tuple[BookLevel, ...], Field(description="卖一至卖五，数量为股")] = ()
    auction: Annotated[AuctionResult | None, Field(description="最终竞价价量及可用性")] = None
    session: Annotated[AuctionSession | None, Field(description="请求的竞价场次，连续竞价为空")] = None
    problem: Annotated[Problem | None, Field(description="无法使用的原因")] = None

    def eligible_after(self, effective_at: datetime) -> bool:
        """
        仅交付生效后采集且有依据的更新。可靠市场时点也必须严格晚于委托生效时点。
        """
        return (
            self.status == "new"
            and self.stamp is not None
            and self.stamp.received_at > effective_at
            and (self.session is None or auction_at(self.stamp.trading_date, self.session) > effective_at)
            and (self.stamp.source_time is None or self.stamp.source_time > effective_at)
        )


class MarketHistoryCacheStatus(Form):
    """
    独立本地历史行情缓存库的占用与覆盖范围统计。
    """

    size_bytes: int = Field(ge=0, description="本地历史行情缓存库及其 WAL 伴随文件占用的总字节数")
    security_count: int = Field(ge=0, description="已缓存独立证券数量")
    day_count: int = Field(ge=0, description="已缓存独立历史交易日数量")
    min_trading_date: date | None = Field(default=None, description="已缓存的最早历史交易日；缓存为空时为空")
    max_trading_date: date | None = Field(default=None, description="已缓存的最晚历史交易日；缓存为空时为空")


@dataclass(frozen=True)
class OpenAuctionMatchingSnapshot:
    """
    指定历史交易日 `09:25` 开盘集合竞价的回测撮合行情快照。
    """

    security: Security
    trading_date: date
    price: Decimal | None
    volume_shares: int | None
    unmatched_shares: int | None
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    suspended: bool
    volume_from_first_minute: bool = False


@dataclass(frozen=True)
class MinuteMatchingSnapshot:
    """
    指定历史交易日连续竞价单根已完成 1 分钟线的回测撮合行情快照。
    """

    security: Security
    trading_date: date
    bar: HistoricalMinuteBar | None
    series_kind: HistoricalMinuteKind
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    suspended: bool


@dataclass(frozen=True)
class CloseAuctionMatchingSnapshot:
    """
    指定历史交易日 `15:00` 收盘集合竞价的回测撮合行情快照。
    """

    security: Security
    trading_date: date
    price: Decimal | None
    volume_shares: int | None
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    suspended: bool


@dataclass(frozen=True)
class FineMatchingDayContext:
    """
    指定历史交易日供精细模式按需撮合使用的全天历史分笔、停牌状态与涨跌停边界上下文。
    """

    security: Security
    trading_date: date
    trades: HistoricalTrades | None
    missing_reason: str | None
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    open_auction_unmatched_shares: int | None
    suspended: bool


@dataclass(frozen=True)
class HistoricalApproximations:
    """
    历史回测与画布回放的三项显式历史近似开关。

    `book_pricing` 默认开启；`static_facts`（静态行业、所属板块、场内 ETF 当日回转及特殊涨跌停比例近似）与
    `non_pit_sources`（非时点选股目录近似）默认关闭。
    """

    book_pricing: bool = True
    static_facts: bool = False
    non_pit_sources: bool = False


@dataclass(frozen=True)
class ApproximationUsageSnapshot:
    """
    历史近似实际触发情况与远期 240 点历史分时使用日期的只读快照。
    """

    book_pricing: bool
    static_facts: bool
    non_pit_sources: bool
    book_pricing_count: int
    static_facts_count: int
    non_pit_sources_count: int
    unknown_listing_count: int
    tick_series_days: tuple[date, ...]


class ApproximationUsageTracker:
    """
    线程安全的历史近似使用与远期 240 点历史分时使用日期记录器。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._book_pricing_count = 0
        self._static_facts_count = 0
        self._non_pit_sources_count = 0
        self._unknown_listings: set[Security] = set()
        self._tick_series_days: set[date] = set()

    def record_book_pricing(self) -> None:
        """
        记录一次盘口档位定价近似使用。
        """
        with self._lock:
            self._book_pricing_count += 1

    def record_static_facts(self) -> None:
        """
        记录一次静态板块/行业、ST 或场内 ETF 属性近似使用。
        """
        with self._lock:
            self._static_facts_count += 1

    def record_non_pit_sources(self) -> None:
        """
        记录一次非时点选股目录近似使用。
        """
        with self._lock:
            self._non_pit_sources_count += 1

    def record_unknown_listing(self, security: Security) -> None:
        """
        按证券去重统计近似目录内无法确认上市日期的成员。
        """
        with self._lock:
            self._unknown_listings.add(Security(security.market, security.code))

    def record_tick_series_day(self, trading_date: date) -> None:
        """
        记录在指定历史交易日使用了 240 点历史分时包络替代原生 1 分钟 OHLC K 线。
        """
        with self._lock:
            self._tick_series_days.add(trading_date)

    @property
    def book_pricing_used(self) -> bool:
        """
        返回是否实际使用过盘口档位定价近似。
        """
        with self._lock:
            return self._book_pricing_count > 0

    @property
    def static_facts_used(self) -> bool:
        """
        返回是否实际使用过静态板块/行业或 ETF 属性近似。
        """
        with self._lock:
            return self._static_facts_count > 0

    @property
    def non_pit_sources_used(self) -> bool:
        """
        返回是否实际使用过非时点选股目录近似。
        """
        with self._lock:
            return self._non_pit_sources_count > 0

    @property
    def used_approximations(self) -> tuple[str, ...]:
        """
        按固定顺序返回已实际触发过的历史近似标识元组。
        """
        with self._lock:
            items: list[str] = []
            if self._book_pricing_count > 0:
                items.append("book_pricing")
            if self._static_facts_count > 0:
                items.append("static_facts")
            if self._non_pit_sources_count > 0:
                items.append("non_pit_sources")
            return tuple(items)

    @property
    def tick_series_days(self) -> tuple[date, ...]:
        """
        返回按升序排列、使用过 240 点历史分时包络的交易日元组。
        """
        with self._lock:
            return tuple(sorted(self._tick_series_days))

    def snapshot(self) -> ApproximationUsageSnapshot:
        """
        返回当前近似使用与远期分时日期的线程安全不可变快照。
        """
        with self._lock:
            return ApproximationUsageSnapshot(
                book_pricing=self._book_pricing_count > 0,
                static_facts=self._static_facts_count > 0,
                non_pit_sources=self._non_pit_sources_count > 0,
                book_pricing_count=self._book_pricing_count,
                static_facts_count=self._static_facts_count,
                non_pit_sources_count=self._non_pit_sources_count,
                unknown_listing_count=len(self._unknown_listings),
                tick_series_days=tuple(sorted(self._tick_series_days)),
            )

    def reset(self) -> None:
        """
        清空全部已记录的近似计数与分时日期。
        """
        with self._lock:
            self._book_pricing_count = 0
            self._static_facts_count = 0
            self._non_pit_sources_count = 0
            self._unknown_listings.clear()
            self._tick_series_days.clear()


class MarketData(Protocol):
    """
    提供宿主管理的行情与 XSHG 交易日历。held_days 不含买入日，含判定日。
    """

    def quote(self, security: Security, deadline: datetime) -> Quote: ...

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        """
        按请求日期顺序返回已收盘交易日的龙虎榜。
        """
        ...

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        """
        按升序请求已收盘交易日，只有完整名单才能证明未命中。
        """
        ...

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        """
        仅为名单覆盖未知且无原始事件的日期补充指定证券的收盘状态。
        """
        ...

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        """
        按因子字段批量固定快照，不读盘口；缺证券逐项返回 Problem，公共读取失败抛 Rejected。
        """
        ...

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按因子所需名称、品种分类、风险警示（`st`）、停牌位（`suspended`）、股本、上市日期、行业及板块批量读取；缺证券与公共失败分别表达。
        """
        ...

    def history(
        self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, refresh: bool = False
    ) -> History: ...

    def history_many(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> dict[Security, History | Problem]:
        """
        按相同窗口与截止时刻批量读取升序实际 K 线；缺根数或成员级读取失败逐项返回 Problem，公共故障抛 Rejected。
        """
        ...

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts: ...

    def cached_name(self, security: Security) -> str | None:
        """
        只读本进程已缓存的当日证券名称，不发起外部读取；未知时返回 None。
        """
        ...

    def trading_day(self, day: date) -> Literal["open", "closed", "unknown"]: ...

    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        """
        返回截至指定日（含）的升序交易日，不足指定数量时拒绝。
        """
        ...

    def held_days(self, bought: date, as_of: date) -> int: ...


__all__ = [
    "AUCTION_COLLECT_DELAY",
    "ApproximationUsageSnapshot",
    "ApproximationUsageTracker",
    "AuctionResult",
    "AuctionSession",
    "Bar",
    "BookLevel",
    "CapitalChanges",
    "CloseAuctionMatchingSnapshot",
    "CorporateAction",
    "DragonBoard",
    "FineMatchingDayContext",
    "HistoricalApproximations",
    "HistoricalDailyBar",
    "HistoricalDailyBars",
    "HistoricalDayFacts",
    "HistoricalIntraday",
    "HistoricalMinuteBar",
    "HistoricalMinuteKind",
    "HistoricalTradeKind",
    "HistoricalTradeSide",
    "HistoricalTradeTick",
    "HistoricalTradeTimePrecision",
    "HistoricalTrades",
    "History",
    "InputSpec",
    "LimitBasis",
    "LimitEvent",
    "LimitEvents",
    "MarketData",
    "MarketDemand",
    "MarketHistoryCacheStatus",
    "MarketUpdate",
    "MinuteMatchingSnapshot",
    "OpenAuctionMatchingSnapshot",
    "Quote",
    "SecurityFacts",
    "Stamp",
    "auction_at",
    "auction_collect_at",
    "continuous_session_start",
]
