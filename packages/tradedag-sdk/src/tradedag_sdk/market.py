"""
行情来源能力 v9 公开契约；全量采用纯批量原语，支持历史日线/分时整页无损回传、日度主力资金净流入及 09:25 开盘竞价批量读取，插件自行处理分批、分页、串行与重试，返回标准数据模型。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime

from .data import (
    AuctionResult,
    AuctionSession,
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDailyMoneyFlow,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    HistoricalOpeningAuction,
    HistoricalPriceLimits,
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
)
from .plugin import StopSignal
from .types import Problem, Rejected, Security

MARKET_CAPABILITY_ID = "market"
MARKET_API_VERSION = 9


class MarketCapability(ABC):
    """
    由插件 `Plugin.capability("market")` 返回的行情能力对象契约（v9 纯批量原语）。

    仅承担原生批量读取，不包含交易日历、缓存或宿主新鲜度策略；
    不承担插件级资源关闭，释放由宿主排空宿主行情服务后调用 `Plugin.close()` 完成。
    """

    def auction(
        self,
        security: Security,
        day: date,
        session: AuctionSession,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> AuctionResult:
        """
        读取当日指定场次最终成交价量，无法验证的字段保留缺失原因。整场不可用时可直接拒绝。
        """
        raise Rejected(Problem("missing_input", "行情来源未提供该场最终竞价结果。", subject=security))

    def dragon_board(
        self, day: date, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> DragonBoard:
        """
        可选能力：读取指定交易日的全市场龙虎榜，不得以最新榜单代替。
        """
        raise Rejected(Problem("read_failed", "行情来源未提供逐日龙虎榜。"))

    def limit_events(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> LimitEvents:
        """
        批量读取市场逐日事件。仅声明有完整性依据的交易日；无法读取时整体拒绝。
        """
        raise Rejected(Problem("read_failed", "行情来源未提供逐日涨停事件。"))

    @abstractmethod
    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        """
        按字段批量读取实时报价快照；当 `fields` 包含 `"book"` 时同步读取五档盘口（保留独立 `book_stamp`，参考指数跳过盘口），
        否则不读取五档盘口。涨跌幅字段 `change_rate` 采用比例口径（`0.05` 表示 `5%`）；支持按需请求 `iopv`（场内 ETF 实时参考净值，
        精确至 `0.0001` 元）与开盘集合竞价未匹配字段 `auction_unmatched_amount`（元，买余为正、卖余为负）、
        `auction_unmatched_ratio`（比例口径，`-0.03` 表示 `-3%`）。
        价格单位元、数量单位股（或份），缺失不补零；成员级故障以 Problem 返回，公共故障整体抛 Rejected。

        :param securities: 去重后的目标证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的报价字段名集合（含可选 `"book"`）。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 Quote 或 Problem。
        :raises Rejected: 公共超时或传输故障时抛出。
        """
        ...

    @abstractmethod
    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按所需字段批量读取证券辅助事实（统一支持 `name`、`ordinary_a_share`、`exchange_traded_etf`、`t_plus_zero`、
        `st`、`suspended`、`upper_limit`、`lower_limit`、`circulating_shares`、`total_shares`、`listing_date`、
        `industry`、`blocks`）。
        仅 `"suspended"` 在 `fields` 中时查询停牌位，仅 `"st"` 在 `fields` 中时填充风险警示状态，
        仅 `"upper_limit"` 或 `"lower_limit"` 在 `fields` 中时读取当日涨跌停价（无涨跌幅限制或参考指数为 None，
        字段级软失败记录在 `SecurityFacts.problems` 中，不覆盖其余正常字段）；
        字段 `name` 对应 `SecurityFacts.security.name`，未取得当日名称时为 None，不沿用请求名称。
        成员级故障以 Problem 返回，公共故障整体抛 Rejected。

        :param securities: 去重后的目标证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的辅助事实字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 SecurityFacts 或 Problem。
        :raises Rejected: 公共超时或传输故障时抛出。
        """
        ...

    @abstractmethod
    def histories(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        """
        按相同请求窗口与截止时刻批量读取升序实际 K 线；单只根数不足或缺失返回成员级 Problem（如 `history_short`），
        公共超时或传输故障整体抛出 Rejected。

        :param securities: 去重后的目标证券列表。
        :param spec: 周期、复权、是否含进行中 K 线及窗口根数。
        :param as_of: 历史窗口截止时刻。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的升序 History 或 Problem。
        :raises Rejected: 公共超时或传输故障时抛出。
        """
        ...

    @abstractmethod
    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        """
        批量读取指定历史交易日的升序 1 分钟分时或 K 线序列；停牌无交易日返回合法空序列。
        当同一上游分页顺带取回相邻完整历史交易日时，可通过 `HistoricalIntraday.extra_days` 无损附带返回，
        供宿主拆日落库缓存（宿主存库时会剥离 `extra_days=()`）。
        成员级缺失或单只读取失败以 Problem 返回，公共超时或传输故障整体抛出 Rejected。

        :param securities: 去重后的目标证券列表。
        :param trading_date: 目标历史交易日（北京时间自然日）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的单日历史 1 分钟序列对象或 Problem。
        :raises Rejected: 公共超时或传输故障时抛出。
        """
        ...

    @abstractmethod
    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        """
        批量读取指定证券在 `[start_date, end_date]` 区间（含起止日）的不复权历史日线，升序返回。
        插件可无损返回宽于请求区间的实际覆盖 `[start_date, end_date]`（含同一上游分页顺带取回的相邻已收盘交易日），
        并在上游触及该证券最早可用历史时置 `exhausted_start=True`。
        无可交易日线时允许 `bars` 为空；成员级故障以 Problem 返回，区间非法、公共超时或传输故障整体抛出 Rejected。

        :param securities: 去重后的目标证券列表。
        :param start_date: 区间起始交易日（含）。
        :param end_date: 区间结束交易日（含）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的不复权历史日线区间对象或 Problem。
        :raises Rejected: 区间非法、公共超时或传输故障时抛出。
        """
        ...

    @abstractmethod
    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        """
        批量读取指定证券的除权除息与股本变动记录，按生效除权日升序返回。
        成员级故障以 Problem 返回，公共超时或传输故障整体抛出 Rejected。

        :param securities: 去重后的目标证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的除权除息与股本变动记录集合或 Problem。
        :raises Rejected: 公共超时或传输故障时抛出。
        """
        ...

    def historical_trades(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalTrades:
        """
        可选能力：按需读取指定证券单个历史交易日的全天历史分笔成交明细，按真实先后顺序排列。

        缺失或当前行情来源不支持历史分笔时抛出标准 `Rejected(Problem("missing_input", ...))`。
        """
        raise Rejected(Problem("missing_input", "当前行情来源未提供历史分笔成交明细。", subject=security))

    def daily_money_flows(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
        """
        可选能力：批量读取指定证券在 `[start_date, end_date]` 区间（含起止日）的日度主力资金净流入序列（单位元），
        按交易日升序返回。插件可无损返回宽于请求区间的实际覆盖范围，并在触及最早可用历史时置 `exhausted_start=True`。

        当前行情来源未提供时默认返回空字典；单个成员缺失逐项返回 Problem，区间非法或公共故障整体抛出 Rejected。
        """
        return {}

    def opening_auctions(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalOpeningAuction | Problem]:
        """
        可选能力：批量读取指定历史交易日 09:25 开盘集合竞价价格、匹配股数及未匹配净量/净额。

        当前行情来源未提供时默认返回空字典；单个成员缺失逐项返回 Problem，公共故障整体抛出 Rejected。
        """
        return {}

    @property
    def supports_historical_price_limits(self) -> bool:
        """
        宿主据此跳过未实现历史交易限制读取的来源，插件覆写读取方法后自动启用。
        """
        return type(self).historical_price_limits is not MarketCapability.historical_price_limits

    def historical_price_limits(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalPriceLimits | Problem]:
        """
        批量读取指定交易日开市前已知的原始涨跌停价、风险警示状态及无涨跌幅限制标志。
        禁止用当日成交或收盘结果、当前快照及规则推算值填充。未提供此能力时默认返回空字典，
        成员级失败返回 Problem，公共故障整体抛出 Rejected。
        """
        return {}


__all__ = [
    "MARKET_API_VERSION",
    "MARKET_CAPABILITY_ID",
    "AuctionResult",
    "AuctionSession",
    "CapitalChanges",
    "CorporateAction",
    "DragonBoard",
    "HistoricalDailyBar",
    "HistoricalDailyBars",
    "HistoricalDailyMoneyFlow",
    "HistoricalDailyMoneyFlows",
    "HistoricalIntraday",
    "HistoricalMinuteBar",
    "HistoricalMinuteKind",
    "HistoricalOpeningAuction",
    "HistoricalPriceLimits",
    "HistoricalTradeKind",
    "HistoricalTradeSide",
    "HistoricalTradeTick",
    "HistoricalTradeTimePrecision",
    "HistoricalTrades",
    "LimitBasis",
    "LimitEvent",
    "LimitEvents",
    "MarketCapability",
    "StopSignal",
]
