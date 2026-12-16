"""
P02 数据读取合同。deadline 为本次读取的绝对截止时点，排队或重试均不延长它。
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import Field

from .common import Problem, Security


@dataclass(frozen=True)
class Strategy:
    """
    单个选股来源插件提供的一个外部策略。
    """

    plugin_id: Annotated[str, Field(description="选股来源插件标识")]
    strategy_id: Annotated[str, Field(description="外部策略标识")]
    name: Annotated[str, Field(description="策略显示名称")]


@dataclass(frozen=True)
class StrategyGroup:
    """
    按选股来源插件分组的策略目录；不可用插件保留分组及脱敏原因供界面提示。
    """

    plugin_id: Annotated[str, Field(description="选股来源插件标识")]
    plugin_name: Annotated[str, Field(description="选股来源插件显示名称")]
    available: Annotated[bool, Field(description="该来源插件当前运行态是否可用")]
    reason: Annotated[str | None, Field(description="插件不可用时的脱敏原因")] = None
    strategies: Annotated[tuple[Strategy, ...], Field(description="该插件提供的策略列表")] = ()


@dataclass(frozen=True)
class SourceResult:
    """
    ready 才交付完整快照，零成员是成功空；pending 提供下一检查时刻及截止，不交付部分名单。
    received_at 保留来源实际观测时点；可重试错误在 problem 中说明，终止失败抛 Rejected。
    """

    plugin_id: str
    strategy_id: str
    trading_date: date
    status: Literal["ready", "pending"]
    members: tuple[Security, ...]
    received_at: datetime
    deadline: datetime | None = None
    next_check_at: datetime | None = None
    snapshot_id: str | None = None
    problem: Problem | None = None
    names: dict[Security, str] = field(default_factory=dict)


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
    收盘封板推算依据。价格为未复权元价，比例用百分数，参考价已处理当日权益变动。
    """

    security: Security
    trading_date: date
    previous_date: date
    reference: Decimal
    ratio_pct: int
    upper_limit: Decimal
    close: Decimal
    adjusted: bool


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


type AuctionSession = Literal["open", "close"]


def continuous_session_start(now: datetime) -> datetime | None:
    """
    返回当前北京时间连续竞价时段起点，午休及其他非连续竞价时段返回空值。
    """
    local = now.astimezone(timezone(timedelta(hours=8)))
    for start, end in ((time(9, 30), time(11, 30)), (time(13), time(14, 57))):
        if start <= local.time() < end:
            return datetime.combine(local.date(), start, local.tzinfo)
    return None


def auction_at(day: date, session: AuctionSession) -> datetime:
    """
    返回指定场次的北京时间截止点，用于调度及逐笔委托资格判断。
    """
    return datetime.combine(day, time(9, 25) if session == "open" else time(15), timezone(timedelta(hours=8)))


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


@dataclass(frozen=True)
class Quote:
    """
    实际不复权报价；百分数字段 5 表示 5%。high/low 为当日最高/最低价（元），量额为当日累计股数、元。
    缺值不是零，分次读取单独保留依据。problems 随快照固定字段读取失败，field 为对应 Quote 字段名；
    消费方只检查实际依赖的字段，不能把来源失败降级为正常缺值。
    竞价为当日 9:25 最终价格及金额（元）；主力净流入单位元，必须附独立的当日 flow_stamp。
    """

    security: Security
    stamp: Stamp
    last: Decimal | None
    open: Decimal | None
    previous_close: Decimal | None
    change_pct: Decimal | None
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    book_stamp: Stamp | None
    high: Decimal | None
    volume_shares: Decimal | None
    amount: Decimal | None
    low: Decimal | None
    problems: tuple[Problem, ...]
    auction_price: Decimal | None = None
    auction_amount: Decimal | None = None
    main_net_inflow: Decimal | None = None
    flow_stamp: Stamp | None = None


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
    当前辅助事实；None 为未知，不以空名单证明正常。
    股本按需读取，单位股；finance_stamp 保留股本和上市日期的独立采集依据。
    """

    security: Security
    stamp: Stamp
    name: str | None
    ordinary_a_share: bool | None
    st: bool | None
    suspended: bool | None
    circulating_shares: Decimal | None = None
    total_shares: Decimal | None = None
    finance_stamp: Stamp | None = None
    listing_date: date | None = None
    industry: str | None = None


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
    """

    stamp: Stamp
    complete_days: frozenset[date]
    events: tuple[LimitEvent, ...]
    requested_days: tuple[date, ...] = ()


class Sources(Protocol):
    """
    P02 汇总多选股来源插件的目录、共享进度及完整快照；P04 按返回的期限和下次检查时刻推进本轮。
    """

    def strategies(self) -> tuple[Strategy, ...]: ...
    def strategy_groups(self) -> tuple[StrategyGroup, ...]: ...
    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult: ...


class MarketData(Protocol):
    """
    P02 提供单选行情插件能力及固定本地 XSHG 日历。held_days 不含买入日，含判定日。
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
        按因子所需名称、股本、上市日期及行业批量读取；不附带停牌请求，缺证券与公共失败分别表达。
        """
        ...

    def history(
        self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, refresh: bool = False
    ) -> History: ...
    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts: ...
    def cached_name(self, security: Security) -> str | None:
        """
        只读本进程已缓存的证券名称，不发起外部读取；未知时返回 None。
        """
        ...

    def trading_day(self, day: date) -> Literal["open", "closed", "unknown"]: ...
    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        """
        返回截至指定日（含）的升序交易日，不足指定数量时拒绝。
        """
        ...

    def held_days(self, bought: date, as_of: date) -> int: ...
