"""
历史回测与画布回放的配置、假设披露、回测单元核算及逐日逐轮追溯契约。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, cast

from pydantic import ConfigDict, Field, model_validator, with_config

from .common import Problem, Security, Side
from .execution import BookedFill, FillRecord, Order, Plan
from .formulas import FormulaSnapshot
from .ledger import FeeRule, Position, TradingEnvironment
from .trace import TracePlanningSkip
from .watchlists import WatchlistDiff
from .workflows import Graph, NodeResult, Run

type BacktestMatchingMode = Literal["standard", "fine"]
type BacktestFineFallback = Literal["downgrade", "strict"]
type BacktestSlippageMode = Literal["ticks", "bps"]
type ReplayTriggerKind = Literal["daily", "interval", "manual", "order_event", "watchlist_event"]
type ApproximationKey = Literal["book_pricing", "static_facts", "non_pit_sources"]
type ReplayCancelOutcome = Literal["confirmed", "deferred_after_auction", "already_requested", "rejected"]
type ReplayRunStatus = Literal["succeeded", "partial", "failed", "timed_out", "interrupted"]
type UnsettledHoldingStatus = Literal["suspended", "delisted", "no_subsequent_data"]
type HoldingValuationStatus = Literal["normal", "suspended", "delisted", "no_subsequent_data"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestApproximations:
    """
    历史回测与画布回放的三项显式历史近似开关。
    `book_pricing` 默认开启；`static_facts` 与 `non_pit_sources` 默认关闭。
    """

    book_pricing: Annotated[
        bool,
        Field(description="盘口档位定价近似：无历史五档盘口时按最新价结合档位最小报价单位折算限价"),
    ] = True
    static_facts: Annotated[
        bool,
        Field(description="静态板块/行业与场内 ETF 属性近似：缺失历史当日快照时借用当前静态快照"),
    ] = False
    non_pit_sources: Annotated[
        bool,
        Field(description="非时点选股目录近似：允许使用非历史时点选股目录并按上市日期不晚于交易日过滤"),
    ] = False


def _unset_slippage_value() -> Decimal:
    return cast(Decimal, None)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestMatchingConfig:
    """
    回测撮合模式、缺分笔降级策略、滑点与成交量参与比例上限配置。
    """

    matching_mode: Annotated[
        BacktestMatchingMode,
        Field(description="回测撮合模式：standard 标准模式（分钟行情），fine 精细模式（按需历史分笔）"),
    ] = "standard"
    fine_fallback: Annotated[
        BacktestFineFallback,
        Field(description="精细模式缺失历史分笔时的处理策略：downgrade 自动降级至标准模式，strict 标记委托失败"),
    ] = "downgrade"
    slippage_mode: Annotated[
        BacktestSlippageMode,
        Field(description="滑点单位：ticks 按最小报价单位跳数，bps 按基点（万分之一）"),
    ] = "ticks"
    slippage_value: Annotated[
        Decimal,
        Field(
            default_factory=_unset_slippage_value,
            ge=0,
            description="单边滑点数值，非负；省略时标准模式默认 1 跳，精细模式默认 0 跳",
        ),
    ] = field(default_factory=_unset_slippage_value)
    volume_participation_cap: Annotated[
        Decimal | None,
        Field(description="单步可成交量占市场成交量的比例上限（0 < cap <= 1，如 0.25 表示 25%）；为空表示不限"),
    ] = Decimal("0.25")

    @model_validator(mode="before")
    @classmethod
    def _resolve_default_slippage(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("slippage_value") is None:
            mode = data.get("matching_mode", "standard")
            return {**data, "slippage_value": Decimal(0) if mode == "fine" else Decimal(1)}
        return data

    def __post_init__(self) -> None:
        if self.slippage_value is None:
            object.__setattr__(
                self,
                "slippage_value",
                Decimal(0) if self.matching_mode == "fine" else Decimal(1),
            )


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestUnitOverride:
    """
    回测启动时按原交易单元标识覆写初始资金（元，正数且精确到分）与费用规则。
    """

    initial_capital: Annotated[
        Decimal | None,
        Field(default=None, description="覆写回测单元初始资金（元，须大于 0 且精确到分）；为空时采用单元默认本金"),
    ] = None
    fee_rule: Annotated[
        FeeRule | None,
        Field(default=None, description="覆写回测单元普通股票与场内 ETF 差异化费用规则；为空时继承原单元适用规则"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestUnitConfig:
    """
    沙箱内空仓起步的回测单元锁定配置；继承原交易单元风控上限与适用费用规则。
    """

    unit_id: Annotated[str, Field(description="与原交易单元一对一对应的回测单元标识")]
    name: Annotated[str, Field(description="回测单元展示名称")]
    source_environment: Annotated[
        TradingEnvironment,
        Field(description="原交易单元所属环境（live 或 simulated），回测内统一按独立单元隔离规划"),
    ]
    max_holdings: Annotated[int, Field(ge=1, description="最大持股数量上限")]
    max_single_position_pct: Annotated[
        Decimal | None,
        Field(description="可选单股最大仓位比例上限（0 < pct <= 1）；为空表示不限"),
    ]
    initial_capital: Annotated[Decimal, Field(description="回测起始本金（元，精确到分）")]
    fee_rule: Annotated[FeeRule, Field(description="锁定的普通股票与场内 ETF 费用规则")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CoalescedTriggerNotice:
    """
    周期小于 60 秒的间隔触发入口在 1 分钟虚拟时钟下自动合并为 60 秒步长的披露记录。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    node_id: Annotated[str, Field(description="触发入口节点标识")]
    entry_name: Annotated[str, Field(description="触发入口展示名称")]
    original_seconds: Annotated[int, Field(ge=1, description="原配置的间隔秒数（< 60）")]
    coalesced_seconds: Annotated[int, Field(ge=60, description="回测中合并后的有效步长秒数（固定 60 秒）")] = 60


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FineDegradationRecord:
    """
    精细模式因缺失历史分笔成交自动回退至标准模式分钟行情撮合的披露明细。
    """

    security: Annotated[Security, Field(description="发生降级的证券")]
    trading_date: Annotated[date, Field(description="发生降级的交易日")]
    order_count: Annotated[int, Field(ge=1, description="该证券当日降级撮合的委托笔数")]
    reason: Annotated[str, Field(description="历史分笔缺失原因")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnsettledHoldingWarning:
    """
    回测或画布回放结束时因停牌、退市或缺少后续历史行情而无法在期末交易了结的尾部持仓警示记录。
    """

    unit_id: Annotated[str, Field(description="所属回测单元标识")]
    security: Annotated[Security, Field(description="未了结持仓证券")]
    shares: Annotated[int, Field(ge=1, description="期末剩余持仓股数或份数")]
    status: Annotated[
        UnsettledHoldingStatus,
        Field(description="未了结状态类别：suspended 期末停牌、delisted 已退市、no_subsequent_data 无后续历史行情"),
    ]
    last_valuation_price: Annotated[
        Decimal,
        Field(description="采用的最新有效估值价格（元，含停牌期间除权参考价修正）"),
    ]
    market_value: Annotated[Decimal, Field(description="按期末冻结估值价格计算的持仓市值（元）")]
    last_price_date: Annotated[date | None, Field(description="最近一次实际成交收盘价所属交易日")]
    reason: Annotated[str, Field(description="停牌、退市或无后续历史行情警示说明")]


UnresolvedHoldingWarning = UnsettledHoldingWarning


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestAssumptionsSummary:
    """
    回测与画布回放假设及数据质量汇总：披露近似开关使用计数、亚分钟合并、远期分时包络、分笔降级与停牌退市警示。
    """

    approximations: Annotated[BacktestApproximations, Field(description="本次运行锁定的历史近似开关配置")]
    used_approximations: Annotated[
        tuple[ApproximationKey, ...],
        Field(description="运行期间实际触发过的历史近似标识列表"),
    ] = ()
    book_pricing_count: Annotated[int, Field(ge=0, description="盘口档位定价近似实际触发次数")] = 0
    static_facts_count: Annotated[int, Field(ge=0, description="静态板块/行业与场内 ETF 属性近似实际触发次数")] = 0
    non_pit_sources_count: Annotated[int, Field(ge=0, description="非时点选股目录近似实际触发次数")] = 0
    coalesced_triggers: Annotated[
        tuple[CoalescedTriggerNotice, ...],
        Field(description="被自动合并为每分钟至多触发 1 次的亚分钟间隔入口列表"),
    ] = ()
    tick_series_days: Annotated[
        tuple[date, ...],
        Field(description="使用远期 240 点历史分时包络替代原生 1 分钟 OHLC K 线的交易日列表"),
    ] = ()
    fine_degraded_order_count: Annotated[
        int,
        Field(ge=0, description="精细模式自动降级为标准模式撮合的委托总笔数"),
    ] = 0
    fine_degradations: Annotated[
        tuple[FineDegradationRecord, ...],
        Field(description="精细模式分笔缺失降级标的与交易日清单"),
    ] = ()
    unsettled_holdings: Annotated[
        tuple[UnsettledHoldingWarning, ...],
        Field(description="回测尾部未了结的停牌、退市或无后续历史行情持仓警示清单"),
    ] = ()
    dividend_tax_note: Annotated[
        str,
        Field(description="除权派息红利税核算口径说明"),
    ] = "现金分红按税前全额计入回测单元可用现金，不模拟持股期限差异化红利税"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDailySnapshot:
    """
    组合汇总或单回测单元在单个历史交易日收盘后的资产与净值快照。
    """

    trading_date: Annotated[date, Field(description="交易日")]
    cash: Annotated[Decimal, Field(description="日终现金余额（元）")]
    reserved_cash: Annotated[Decimal, Field(description="日终冻结买入资金（元，日终余单释放后为 0）")]
    market_value: Annotated[Decimal, Field(description="日终持仓总市值（元）")]
    total_equity: Annotated[Decimal, Field(description="日终总资产（现金加持仓市值，元）")]
    nav: Annotated[Decimal, Field(description="以初始资金归一为 1.0 的日终单位净值")]
    daily_pnl: Annotated[Decimal, Field(description="当日总资产变动盈亏（元）")]
    daily_return_pct: Annotated[Decimal, Field(description="当日收益率百分比（如 1.25 表示 +1.25%）")]
    holding_count: Annotated[int, Field(ge=0, description="日终持有证券只数")]
    order_count: Annotated[int, Field(ge=0, description="当日提交委托笔数")]
    fill_count: Annotated[int, Field(ge=0, description="当日成交笔数")]
    turnover_amount: Annotated[Decimal, Field(description="当日买卖双边成交总额（元）")]
    fee_amount: Annotated[Decimal, Field(description="当日发生交易总费用（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDividendRecord:
    """
    回测交易日盘前开盘结算阶段针对隔夜持仓生成的独立除权派息与送转股账本流水；
    现金分红按税前全额计入回测单元可用现金（不模拟持股期限差异化红利税），计入总资产与投资收益。
    """

    dividend_id: Annotated[str, Field(description="除权派息账本流水标识")]
    unit_id: Annotated[str, Field(description="所属回测单元标识")]
    security: Annotated[Security, Field(description="发生除权除息的持仓证券")]
    ex_date: Annotated[date, Field(description="生效除权除息交易日")]
    base_shares: Annotated[int, Field(ge=1, description="除权除息登记基准持仓股数或份数（前一交易日收盘持仓）")]
    cash_dividend_per_10: Annotated[Decimal, Field(ge=0, description="每 10 股或份派发现金红利（元，税前）")]
    bonus_shares_per_10: Annotated[Decimal, Field(ge=0, description="每 10 股或份送股与转增股合计数量")]
    cash_payout: Annotated[Decimal, Field(ge=0, description="四舍五入到分计入回测单元可用现金的分红金额（元）")]
    added_shares: Annotated[int, Field(ge=0, description="送股与转增股实际增加的总股数或份数")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestHoldingSummary:
    """
    回测单元期末单只剩余持仓的成本、最新估值、持有交易日数及停牌退市状态摘要。
    """

    unit_id: Annotated[str, Field(description="所属回测单元标识")]
    security: Annotated[Security, Field(description="持仓证券")]
    shares: Annotated[int, Field(ge=1, description="期末持仓股数或份数")]
    sellable_shares: Annotated[int, Field(ge=0, description="截至期末交易日的可卖股数或份数")]
    cost_price: Annotated[Decimal, Field(description="含买入费用且经送转股摊薄后的持仓成本价（元）")]
    valuation_price: Annotated[Decimal, Field(description="期末收盘采用的有效估值价格（元）")]
    market_value: Annotated[Decimal, Field(description="期末持仓市值（元）")]
    unrealized_pnl: Annotated[Decimal, Field(description="期末持仓浮动盈亏（元，未扣尚未发生的卖出费用）")]
    return_pct: Annotated[Decimal, Field(description="期末持仓收益率百分比")]
    earliest_buy_date: Annotated[date, Field(description="最早尚有剩余份额的买入批次成交日")]
    held_days: Annotated[int, Field(ge=0, description="截至期末交易日的持有交易日数")]
    valuation_status: Annotated[
        HoldingValuationStatus,
        Field(
            description="期末估值状态：normal 正常收盘、suspended 停牌估值、delisted 退市冻结、no_subsequent_data 无后续行情冻结"
        ),
    ] = "normal"
    last_price_date: Annotated[date | None, Field(description="最近一次实际成交收盘价所属交易日")] = None
    warning_reason: Annotated[str | None, Field(description="未了结停牌、退市或无后续行情警示说明；正常交易时为空")] = (
        None
    )


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestUnitSummary:
    """
    单个回测单元在回测区间结束时的资产、收益、交易计数、期末持仓与逐日快照汇总。
    """

    config: Annotated[BacktestUnitConfig, Field(description="回测单元锁定配置")]
    ending_cash: Annotated[Decimal, Field(description="期末现金余额（元）")]
    reserved_cash: Annotated[Decimal, Field(description="期末预占现金（元）")]
    ending_market_value: Annotated[Decimal, Field(description="期末持仓市值（元）")]
    ending_equity: Annotated[Decimal, Field(description="期末总资产（元）")]
    ending_nav: Annotated[Decimal, Field(description="期末单位净值（起始为 1.0）")]
    total_return_pct: Annotated[Decimal, Field(description="区间累计收益率百分比（如 5.20 表示 +5.20%）")]
    order_count: Annotated[int, Field(ge=0, description="区间累计委托笔数")]
    fill_count: Annotated[int, Field(ge=0, description="区间累计成交笔数")]
    cancelled_order_count: Annotated[int, Field(ge=0, description="区间含已撤余量的终结委托笔数")]
    total_fee: Annotated[Decimal, Field(description="区间累计交易费用（元）")]
    dividend_count: Annotated[int, Field(ge=0, description="区间除权派息与送转股结算笔数")] = 0
    total_cash_dividend: Annotated[Decimal, Field(ge=0, description="区间累计现金分红入账总额（元）")] = Decimal("0.00")
    positions: Annotated[tuple[Position, ...], Field(description="期末剩余持仓列表")] = ()
    holdings: Annotated[
        tuple[BacktestHoldingSummary, ...],
        Field(description="期末剩余持仓估值、持有交易日数与停牌退市状态摘要列表"),
    ] = ()
    unsettled_holdings: Annotated[
        tuple[UnsettledHoldingWarning, ...],
        Field(description="本回测单元期末未了结的停牌、退市或无后续历史行情持仓警示清单"),
    ] = ()
    daily_snapshots: Annotated[tuple[BacktestDailySnapshot, ...], Field(description="逐交易日收盘资产快照")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ReplayCancelRecord:
    """
    回测与画布回放中撤单节点针对在途委托发起的撤单执行记录（含禁撤窗口顺延记录）。
    """

    cancel_id: Annotated[str, Field(description="撤单动作记录标识")]
    run_id: Annotated[str, Field(description="发起撤单的工作流轮次标识")]
    workflow_id: Annotated[str, Field(description="发起撤单的工作流标识")]
    node_id: Annotated[str, Field(description="撤单节点标识")]
    order_id: Annotated[str, Field(description="目标在途原单标识")]
    unit_id: Annotated[str, Field(description="所属回测单元标识")]
    security: Annotated[Security, Field(description="委托标的证券")]
    side: Annotated[Side, Field(description="委托买卖方向")]
    requested_at: Annotated[datetime, Field(description="提出撤单的虚拟时刻")]
    outcome: Annotated[
        ReplayCancelOutcome,
        Field(
            description="撤单结果：confirmed 立即撤除、deferred_after_auction 禁撤窗顺延、already_requested 或 rejected"
        ),
    ]
    cancelled_shares: Annotated[int, Field(ge=0, description="实际撤除的未成交股数；顺延或拒绝时为 0")]
    reason: Annotated[str | None, Field(description="顺延或拒绝原因说明")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ReplayRoundSummary:
    """
    画布回放时间轴上的单次工作流触发轮次轻量摘要，携带交易/撤单/入池动作标记供前端快速筛选。
    """

    run_id: Annotated[str, Field(description="回放轮次稳定标识")]
    sequence: Annotated[int, Field(ge=1, description="会话内按虚拟执行顺序递增的轮次序号")]
    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    revision_id: Annotated[str, Field(description="锁定的工作流修订或草稿底稿标识")]
    trading_date: Annotated[date, Field(description="所属虚拟交易日")]
    virtual_time: Annotated[datetime, Field(description="触发执行的虚拟北京时间")]
    entry_id: Annotated[str, Field(description="触发入口节点标识")]
    entry_name: Annotated[str, Field(description="触发入口展示名称")]
    trigger_kind: Annotated[
        ReplayTriggerKind, Field(description="触发类型：daily/interval/manual/order_event/watchlist_event")
    ]
    status: Annotated[ReplayRunStatus, Field(description="轮次执行终态")]
    plan_count: Annotated[int, Field(ge=0, description="本轮生成的有效交易计划笔数")]
    submitted_order_count: Annotated[int, Field(ge=0, description="本轮自动确认提交的在途委托笔数")]
    skip_count: Annotated[int, Field(ge=0, description="本轮规划跳过的交易意图条数")]
    cancel_request_count: Annotated[int, Field(ge=0, description="本轮撤单节点发起的撤单条数")]
    watchlist_change_count: Annotated[int, Field(ge=0, description="本轮产生真实加入或移出的股票池变更次数")]
    has_trade_action: Annotated[bool, Field(description="本轮是否产生交易计划、委托提交或撤单动作")]
    problem: Annotated[Problem | None, Field(description="轮次失败或部分受阻时的主原因")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ReplayDayTimeline:
    """
    画布回放按交易日分组的时间轴摘要及当日全部触发轮次列表。
    """

    trading_date: Annotated[date, Field(description="历史交易日")]
    ending_equity: Annotated[Decimal, Field(description="当日收盘组合总资产（元）")]
    ending_nav: Annotated[Decimal, Field(description="当日收盘组合单位净值")]
    round_count: Annotated[int, Field(ge=0, description="当日触发总轮次数")]
    trade_action_round_count: Annotated[int, Field(ge=0, description="当日含交易或撤单动作的轮次数")]
    order_count: Annotated[int, Field(ge=0, description="当日提交委托笔数")]
    fill_count: Annotated[int, Field(ge=0, description="当日成交笔数")]
    rounds: Annotated[tuple[ReplayRoundSummary, ...], Field(description="按当日虚拟因果顺序排列的轮次列表")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CanvasReplaySessionSummary:
    """
    画布回放会话完整摘要：包含区间起止净值与收益率、近似与合并假设标签、各回测单元汇总、账本与按日按轮时间轴。
    """

    session_id: Annotated[str, Field(description="画布回放内存会话标识")]
    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    source_kind: Annotated[
        Literal["draft", "revision"], Field(description="回放图来源：draft 草稿或 revision 已保存修订")
    ]
    revision_id: Annotated[str, Field(description="回放依据的修订标识或草稿底稿修订标识")]
    start_date: Annotated[date, Field(description="请求的回放起始自然日")]
    end_date: Annotated[date, Field(description="请求的回放结束自然日")]
    trading_days: Annotated[tuple[date, ...], Field(description="区间内实际执行的升序交易日列表")]
    created_at: Annotated[datetime, Field(description="回放会话生成时刻（真实墙钟）")]
    initial_capital: Annotated[Decimal, Field(description="全部参与回测单元的初始资金合计（元）")]
    ending_equity: Annotated[Decimal, Field(description="区间结束时组合总资产合计（元）")]
    starting_nav: Annotated[Decimal, Field(description="起始组合单位净值（恒为 1.0）")]
    ending_nav: Annotated[Decimal, Field(description="期末组合单位净值")]
    total_return_pct: Annotated[Decimal, Field(description="组合区间累计收益率百分比")]
    total_rounds: Annotated[int, Field(ge=0, description="区间累计执行轮次数")]
    trade_action_rounds: Annotated[int, Field(ge=0, description="产生交易或撤单动作的轮次数")]
    order_count: Annotated[int, Field(ge=0, description="区间累计提交委托笔数")]
    fill_count: Annotated[int, Field(ge=0, description="区间累计成交笔数")]
    cancelled_order_count: Annotated[int, Field(ge=0, description="区间含已撤余量的终结委托笔数")]
    matching: Annotated[BacktestMatchingConfig, Field(description="本次回放使用的撮合参数配置")]
    assumptions: Annotated[BacktestAssumptionsSummary, Field(description="本次回放的近似开关、触发合并与降级披露摘要")]
    units: Annotated[tuple[BacktestUnitSummary, ...], Field(description="各回测单元独立资产与净值汇总")]
    portfolio_daily_snapshots: Annotated[
        tuple[BacktestDailySnapshot, ...],
        Field(description="组合汇总逐交易日收盘资产与净值序列"),
    ]
    days: Annotated[tuple[ReplayDayTimeline, ...], Field(description="按交易日组织的触发轮次时间轴")]
    orders: Annotated[tuple[Order, ...], Field(description="沙箱内产生的全部原单记录")] = ()
    plans: Annotated[tuple[Plan, ...], Field(description="沙箱内产生的全部交易计划记录")] = ()
    fills: Annotated[tuple[FillRecord, ...], Field(description="沙箱内产生的全部已入账成交记录")] = ()
    cancels: Annotated[tuple[ReplayCancelRecord, ...], Field(description="沙箱内撤单节点产生的全部撤单执行记录")] = ()
    dividends: Annotated[
        tuple[BacktestDividendRecord, ...],
        Field(description="沙箱内产生的全部盘前除权派息与送转股账本流水"),
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CanvasReplayRunDetail:
    """
    画布回放单轮完整追溯详情：返回冻结画布图、轮次公式快照、各节点计数与该轮关联的计划、跳过、原单、成交与撤单明细。
    """

    session_id: Annotated[str, Field(description="所属画布回放会话标识")]
    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    revision_id: Annotated[str, Field(description="冻结修订或草稿底稿标识")]
    run: Annotated[Run, Field(description="轮次基础元数据")]
    trigger_kind: Annotated[ReplayTriggerKind, Field(description="本轮触发类型")]
    graph: Annotated[Graph, Field(description="回放启动瞬间冻结的工作流图")]
    formula_snapshots: Annotated[tuple[FormulaSnapshot, ...], Field(description="本轮引用的冻结公式快照列表")]
    node_results: Annotated[tuple[NodeResult, ...], Field(description="按拓扑序排列的各节点执行结果与出口计数")]
    plans: Annotated[tuple[Plan, ...], Field(description="本轮生成的交易计划")] = ()
    skips: Annotated[tuple[TracePlanningSkip, ...], Field(description="本轮未生成计划的跳过裁决明细")] = ()
    orders: Annotated[tuple[Order, ...], Field(description="由本轮计划自动确认提交的原单列表")] = ()
    fills: Annotated[tuple[BookedFill, ...], Field(description="上述原单关联的已入账成交明细")] = ()
    cancels: Annotated[tuple[ReplayCancelRecord, ...], Field(description="本轮撤单节点产生的撤单执行记录")] = ()
    watchlist_diffs: Annotated[tuple[WatchlistDiff, ...], Field(description="本轮写入股票池产生的结构化变更差异")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CanvasReplayDeleteResult:
    """
    清除画布回放临时会话的确认回执。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    session_id: Annotated[str, Field(description="目标画布回放会话标识")]
    cleared: Annotated[bool, Field(description="清除前该会话是否存在于内存池中")]
