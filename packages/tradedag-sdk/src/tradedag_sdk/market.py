"""
行情来源能力 v5 公开契约；插件自行处理分批、分页、涨跌停推算、串行与重试，返回标准数据模型。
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
    HistoricalDayFacts,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    HistoricalTradeKind,
    HistoricalTrades,
    HistoricalTradeSide,
    HistoricalTradeTick,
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
MARKET_API_VERSION = 5


class MarketCapability(ABC):
    """
    由插件 `Plugin.capability("market")` 返回的行情能力对象契约（v5）。

    仅承担原生读取，不包含交易日历、缓存或宿主新鲜度策略；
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

    def closing_limits(
        self,
        security: Security,
        days: tuple[date, ...],
        sessions: tuple[date, ...],
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> LimitEvents | None:
        """
        可选。仅返回指定证券缺失日期的收盘状态及推算依据。sessions 为含前五个交易日的连续日历。
        """
        return None

    @abstractmethod
    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        """
        读取单只证券的实时报价与盘口，价格单位元、数量单位股（或份），缺失不补零。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 保留独立报价与盘口采集依据的 Quote。
        :raises Rejected: 读取超时、证券缺失或上游失败时抛出。
        """
        ...

    @abstractmethod
    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        """
        按因子字段批量读取快照，不读取盘口；支持按需请求 `iopv`（场内 ETF 实时参考净值，精确至 0.0001 元）
        与开盘集合竞价未匹配字段 `auction_unmatched_shares`（股/份，买余为正、卖余为负）、
        `auction_unmatched_ratio`（比例口径，-0.03 表示 -3%）。
        单个成员缺失逐项返回 Problem，公共失败整体抛 Rejected。

        :param securities: 去重后的证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 因子依赖的报价字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 Quote 或 Problem。
        :raises Rejected: 公共读取失败或超时时抛出。
        """
        ...

    @abstractmethod
    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        """
        读取单只证券的辅助事实（含品种分类、当日回转标志 `t_plus_zero` 及停牌/ST 状态），
        按需附带股本财务事实与独立采集依据。当日名称写入返回值的 security.name，未知时为 None，不沿用请求名称。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param deadline: 本次读取的绝对截止时点。
        :param financial: 为真时附带总股本与流通股本（单位股）。
        :param stop: 可选协作停止信号。
        :return: 辅助事实对象，未知字段保持 None。
        :raises Rejected: 读取超时、证券缺失或上游失败时抛出。
        """
        ...

    @abstractmethod
    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按所需字段批量读取名称、行业、所属板块（`blocks`）、品种分类、当日回转属性或股本事实；单个成员缺失逐项返回 Problem，公共失败整体抛 Rejected。
        字段 name 对应 SecurityFacts.security.name，未取得当日名称时为 None，不沿用请求名称。

        :param securities: 去重后的证券列表。
        :param deadline: 本次读取的绝对截止时点。
        :param fields: 依赖的辅助事实字段名集合。
        :param stop: 可选协作停止信号。
        :return: 每只请求证券对应的 SecurityFacts 或 Problem。
        :raises Rejected: 公共读取失败或超时时抛出。
        """
        ...

    @abstractmethod
    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        """
        按请求窗口与截止时刻读取实际 K 线，升序返回，缺根数抛 history_short。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param spec: 周期、复权、是否含进行中 K 线及窗口根数。
        :param as_of: 历史窗口截止时刻。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 按时间升序排列的 History。
        :raises Rejected: 根数不足、超时或上游失败时抛出。
        """
        ...

    @abstractmethod
    def intraday_bars(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalIntraday:
        """
        读取指定证券单个历史交易日的升序 1 分钟分时或 K 线序列；停牌无交易日返回合法空序列。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param trading_date: 目标历史交易日（北京时间自然日）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 单日历史 1 分钟序列对象。
        :raises Rejected: 超时、日期不符或上游失败时抛出。
        """
        ...

    def intraday_bars_many(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        """
        批量读取指定历史交易日的升序 1 分钟分时或 K 线序列，序列口径与 `intraday_bars` 完全一致。

        默认逐只回退调用 `intraday_bars`；公共超时或传输故障整体抛出 Rejected，成员级缺失或单只读取失败以 Problem 返回。
        """
        result: dict[Security, HistoricalIntraday | Problem] = {}
        for security in dict.fromkeys(securities):
            try:
                result[security] = self.intraday_bars(security, trading_date, deadline, stop=stop)
            except Rejected as exc:
                if exc.problem.code in ("missing_input", "history_short", "unsupported") or (
                    exc.problem.code == "read_failed" and exc.problem.subject == security
                ):
                    result[security] = exc.problem
                else:
                    raise
        return result

    @abstractmethod
    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalDailyBars:
        """
        读取指定证券在 `[start_date, end_date]` 区间（含起止日）的不复权历史日线，升序返回。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param start_date: 区间起始交易日（含）。
        :param end_date: 区间结束交易日（含）。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 不复权历史日线区间对象；无可交易日线时允许 `bars` 为空。
        :raises Rejected: 区间非法、超时或上游失败时抛出。
        """
        ...

    @abstractmethod
    def capital_changes(
        self,
        security: Security,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> CapitalChanges:
        """
        读取指定证券的除权除息与股本变动记录，按生效除权日升序返回。

        :param security: 目标标的范围证券（沪深普通 A 股、场内 ETF）或参考指数身份。
        :param deadline: 本次读取的绝对截止时点。
        :param stop: 可选协作停止信号。
        :return: 除权除息与股本变动记录集合。
        :raises Rejected: 超时或上游失败时抛出。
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

    def historical_day_facts(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDayFacts | Problem]:
        """
        可选能力：批量读取指定历史交易日的涨跌停边界、每日股本、09:25 开盘竞价及已收盘日度主力净流入。

        当前行情来源未提供时默认返回空字典；单个成员缺失逐项返回 Problem，公共故障整体抛出 Rejected。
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
    "HistoricalDayFacts",
    "HistoricalIntraday",
    "HistoricalMinuteBar",
    "HistoricalMinuteKind",
    "HistoricalTradeKind",
    "HistoricalTradeSide",
    "HistoricalTradeTick",
    "HistoricalTrades",
    "LimitBasis",
    "LimitEvent",
    "LimitEvents",
    "MarketCapability",
    "StopSignal",
]
