"""
行情数据与采集依据公开数据模型。所有模型为纯不可变 dataclass，价格单位元、数量单位股（或份）、缺值保持 None 不补零。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from .types import Problem, Security

type AuctionSession = Literal["open", "close"]
type HistoricalMinuteKind = Literal["ohlc", "tick_series"]
type HistoricalTradeKind = Literal["opening_match", "continuous", "closing_match", "after_hours_fixed"]
type HistoricalTradeSide = Literal["buy", "sell", "neutral"]
type HistoricalTradeTimePrecision = Literal["second", "minute"]


@dataclass(frozen=True)
class InputSpec:
    """
    实际 K 线选择；window 为根数，递推时含显式固定的 W。
    """

    period: Literal["day", "1m", "5m", "15m", "30m", "60m"]
    adjustment: Literal["none", "forward", "backward"]
    include_in_progress: bool
    window: int


@dataclass(frozen=True)
class LimitBasis:
    """
    收盘封板推算依据。价格为未复权元价，比例使用 0..1 小数口径，参考价已处理当日权益变动。
    method 标明推算方式，未参与判定的日期、价格与比例为空。below_high 使用当日最高价 high 排除封板。
    按已收盘成交范围筛选候选限价时，high 和 low 记录当日最高价与最低价。
    """

    security: Security
    trading_date: date
    previous_date: date | None
    reference: Decimal | None
    ratio: Decimal | None
    upper_limit: Decimal | None
    close: Decimal
    adjusted: bool
    method: Literal["rule", "historical", "unrestricted", "below_high", "excluded", "static"] = "rule"
    high: Decimal | None = None
    low: Decimal | None = None


@dataclass(frozen=True)
class Stamp:
    """
    固定输入身份和采集依据。received_at 是成功接收时点。盘口的 source_time 和 sequence
    仅填写可核实的市场更新时间和当日递增序号，两者均缺失时用 identity_problem 说明。
    """

    input_id: str
    received_at: datetime
    source_time: datetime | None
    trading_date: date
    source: str
    limit_basis: tuple[LimitBasis, ...] = ()
    sequence: int | None = None
    identity_problem: str | None = None


@dataclass(frozen=True)
class AuctionResult:
    """
    指定证券、交易日和场次的最终竞价结果。价格为元，成交量为整股，零股和未知分别表达。
    缺失时保留已核实的字段和原因，交易日取 stamp.trading_date。
    """

    security: Security
    stamp: Stamp
    session: AuctionSession
    price: Decimal | None
    shares: int | None
    problem: Problem | None = None


@dataclass(frozen=True)
class BookLevel:
    """
    单个盘口档位（元/股、股），缺档不以相邻档替代。
    """

    rank: int
    price: Decimal
    shares: Decimal


@dataclass(frozen=True)
class Quote:
    """
    实际不复权报价；change_rate 使用 0..1 比例口径（last / previous_close - 1，0.05 表示 5%）。
    high/low 为当日最高/最低价（元），量额为当日累计股数（或份数）、元。
    缺值不是零，分次读取单独保留依据。problems 随快照固定字段读取失败，field 为对应 Quote 字段名；
    消费方只检查实际依赖的字段，不能把来源失败降级为正常缺值。
    auction_amount 为当日 09:25 开盘集合竞价成交额（元）；auction_unmatched_amount 为当日 09:25 开盘集合竞价末点未匹配净额
    （单位元，买余为正、卖余为负，未匹配量为 0 时为 Decimal(0)，指数或缺价格时为 None）；
    auction_unmatched_ratio 为同一末点未匹配净量与已匹配量之比（比例口径，-0.03 表示 -3%，已匹配量为零或指数不适用时为 None）；
    主力净流入单位元，必须附独立的当日 flow_stamp；
    iopv 为场内 ETF 每份基金实时参考净值（元/份，精确至 0.0001 元），按需读取，非 ETF 或无有效正值时保持 None。
    """

    security: Security
    stamp: Stamp
    last: Decimal | None
    open: Decimal | None
    previous_close: Decimal | None
    change_rate: Decimal | None
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    book_stamp: Stamp | None
    high: Decimal | None
    volume_shares: Decimal | None
    amount: Decimal | None
    low: Decimal | None
    problems: tuple[Problem, ...]
    auction_amount: Decimal | None = None
    main_net_inflow: Decimal | None = None
    flow_stamp: Stamp | None = None
    iopv: Decimal | None = None
    auction_unmatched_amount: Decimal | None = None
    auction_unmatched_ratio: Decimal | None = None


@dataclass(frozen=True)
class Bar:
    """
    实际 K 线；时间为所属区间，成交量单位股、成交额元，缺字段不补零。
    """

    start: datetime
    end: datetime
    complete: bool
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume_shares: Decimal | None
    amount: Decimal | None


@dataclass(frozen=True)
class History:
    """
    按时间升序的固定窗口；不足与分页读取失败分别表达。
    """

    security: Security
    spec: InputSpec
    stamp: Stamp
    bars: tuple[Bar, ...]


@dataclass(frozen=True)
class SecurityFacts:
    """
    当前辅助事实；security.name 为当日行情名称，未知时为 None，不沿用请求名称。
    ordinary_a_share 与 exchange_traded_etf 分别表达当日证券目录确认的普通 A 股与场内 ETF 身份；
    t_plus_zero 表达是否支持当日回转交易（普通 A 股为 False，场内 ETF 按实测依据返回 True/False，未知为 None）。
    upper_limit 与 lower_limit 表达当日涨跌停价（元，普通 A 股两位小数、场内 ETF 三位小数；无涨跌幅限制或参考指数为 None）。
    problems 随快照固定字段级读取失败，field 为对应 SecurityFacts 字段名；消费方只检查实际依赖的字段，不能把来源失败降级为正常缺值。
    其他未知字段同样为 None，不以空名单证明正常。
    股本按需读取，单位股；finance_stamp 保留股本和上市日期的独立采集依据。
    """

    security: Security
    stamp: Stamp
    ordinary_a_share: bool | None
    st: bool | None
    suspended: bool | None
    circulating_shares: Decimal | None = None
    total_shares: Decimal | None = None
    finance_stamp: Stamp | None = None
    listing_date: date | None = None
    industry: str | None = None
    exchange_traded_etf: bool | None = None
    t_plus_zero: bool | None = None
    blocks: frozenset[str] | None = None
    upper_limit: Decimal | None = None
    lower_limit: Decimal | None = None
    problems: tuple[Problem, ...] = ()


@dataclass(frozen=True)
class DragonBoard:
    """
    单个交易日的龙虎榜；名单未公布或覆盖无法确认时 members 为 None。
    """

    stamp: Stamp
    trading_date: date
    members: frozenset[Security] | None


@dataclass(frozen=True)
class LimitEvent:
    """
    证券逐日涨停事件。unsealed 仅证明收盘未封板，盘中触板情况未知。封单额单位为元，缺值表示未知。
    """

    security: Security
    trading_date: date
    status: Literal["sealed", "broken", "unsealed"]
    seal_amount: Decimal | None = None
    broken_count: int | None = None


@dataclass(frozen=True)
class LimitEvents:
    """
    完整交易日与逐日事件。只有完整日期内缺席才表示没有涨停事件。
    closing_problems 由宿主补算时按交易日记录，仅供收盘封板状态求值使用。
    """

    stamp: Stamp
    complete_days: frozenset[date]
    events: tuple[LimitEvent, ...]
    requested_days: tuple[date, ...] = ()
    closing_problems: tuple[tuple[date, Problem], ...] = ()


@dataclass(frozen=True)
class HistoricalMinuteBar:
    """
    单日历史 1 分钟记录（不复权元价、成交量单位股或份、成交额单位元）；区间 `[start, end]` 为带时区北京时间。
    """

    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_shares: Decimal | None
    amount: Decimal | None


@dataclass(frozen=True)
class HistoricalIntraday:
    """
    单只证券单个历史交易日的升序 1 分钟序列；区分原生 OHLC 与 240 点历史分时包络，停牌无交易日 `bars` 为空。

    `extra_days` 可选附带同一上游分页顺带取回的相邻完整历史交易日（不含冗余嵌套），供宿主直接落库缓存。
    """

    security: Security
    trading_date: date
    stamp: Stamp
    series_kind: HistoricalMinuteKind
    previous_close: Decimal | None
    open_price: Decimal | None
    bars: tuple[HistoricalMinuteBar, ...]
    extra_days: tuple[HistoricalIntraday, ...] = ()


@dataclass(frozen=True)
class HistoricalTradeTick:
    """
    单条历史分笔成交记录；价格为不复权元价，数量为整股（或份），`index` 保持当日原始升序。
    """

    index: int
    timestamp: datetime
    price: Decimal
    shares: int
    side: HistoricalTradeSide
    kind: HistoricalTradeKind


@dataclass(frozen=True)
class HistoricalTrades:
    """
    单只证券单个历史交易日的全天历史分笔成交明细，按真实先后顺序排列。

    `timestamp_precision` 声明分笔时间戳精度：`"second"` 表示每笔 `timestamp` 为秒级或更细的精确成交时刻；
    `"minute"` 表示上游仅提供分钟桶起点 `HH:MM:00` 及当日升序 `index`（其中 `11:30:00`、`14:57:00`
    等时段末尾边界分笔保持精确边界时刻）。
    """

    security: Security
    trading_date: date
    stamp: Stamp
    previous_close: Decimal | None
    ticks: tuple[HistoricalTradeTick, ...]
    timestamp_precision: HistoricalTradeTimePrecision = "second"


@dataclass(frozen=True)
class HistoricalDailyBar:
    """
    单个交易日的不复权历史日线；价格为元，成交量单位股（或份），成交额单位元。
    """

    trading_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume_shares: Decimal | None
    amount: Decimal | None


@dataclass(frozen=True)
class HistoricalDailyBars:
    """
    单只证券在 `[start_date, end_date]` 区间（含起止日）的升序不复权历史日线；
    `delisted` 标记是否取自退市历史数据；`exhausted_start` 为 True 表示上游已触及该证券最早可用历史，
    `start_date` 之前不存在更早日线。
    """

    security: Security
    start_date: date
    end_date: date
    stamp: Stamp
    bars: tuple[HistoricalDailyBar, ...]
    delisted: bool = False
    exhausted_start: bool = False


@dataclass(frozen=True)
class CorporateAction:
    """
    单次除权除息或股本变动记录；派现、送转与配股口径均为每 10 股，股本变动后口径单位为股。
    """

    ex_date: date
    cash_dividend_per_10: Decimal = Decimal(0)
    bonus_shares_per_10: Decimal = Decimal(0)
    rights_shares_per_10: Decimal = Decimal(0)
    rights_price: Decimal = Decimal(0)
    circulating_shares_after: Decimal | None = None
    total_shares_after: Decimal | None = None


@dataclass(frozen=True)
class CapitalChanges:
    """
    单只证券按生效除权日升序排列的除权除息与股本变动记录集合。
    """

    security: Security
    stamp: Stamp
    actions: tuple[CorporateAction, ...]


@dataclass(frozen=True)
class HistoricalDailyMoneyFlow:
    """
    单个历史交易日的主力资金净流入记录；`main_net_inflow` 单位为元（净流入为正、净流出为负）。
    """

    trading_date: date
    main_net_inflow: Decimal


@dataclass(frozen=True)
class HistoricalDailyMoneyFlows:
    """
    单只证券在 `[start_date, end_date]` 区间（含起止日）按交易日升序排列的日度主力资金净流入序列；
    支持插件无损返回宽于请求区间的实际覆盖范围，`exhausted_start` 为 True 表示已触及最早可用历史。
    """

    security: Security
    start_date: date
    end_date: date
    stamp: Stamp
    flows: tuple[HistoricalDailyMoneyFlow, ...]
    exhausted_start: bool = False


@dataclass(frozen=True)
class HistoricalOpeningAuction:
    """
    单只证券单个历史交易日 09:25 开盘集合竞价快照。

    `price` 单位为元，`matched_shares` 与 `unmatched_shares` 单位为股（或份），
    `unmatched_amount` 单位为元（带符号，买余为正、卖余为负）；停牌、指数或上游不可用时对应字段保持 None。
    """

    security: Security
    trading_date: date
    stamp: Stamp
    price: Decimal | None = None
    matched_shares: int | None = None
    unmatched_shares: int | None = None
    unmatched_amount: Decimal | None = None


@dataclass(frozen=True)
class HistoricalPriceLimits:
    """
    证券在指定交易日开始前已知的原始交易限制，交易日与 stamp.trading_date 一致。
    涨跌停价为不复权元价，st 为当日风险警示状态。各字段未知时保留 None。
    仅在明确无涨跌幅限制时置 unrestricted=True，此时上下限均须为空。
    """

    security: Security
    trading_date: date
    stamp: Stamp
    upper_limit: Decimal | None = None
    lower_limit: Decimal | None = None
    st: bool | None = None
    unrestricted: bool = False

    @property
    def has_price_rule(self) -> bool:
        """
        已确认无价格限制或提供了至少一侧价格时，按原始记录处理，缺失侧保持未知。
        """
        return self.unrestricted or self.upper_limit is not None or self.lower_limit is not None


__all__ = [
    "AuctionResult",
    "AuctionSession",
    "Bar",
    "BookLevel",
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
    "History",
    "InputSpec",
    "LimitBasis",
    "LimitEvent",
    "LimitEvents",
    "Quote",
    "SecurityFacts",
    "Stamp",
]
