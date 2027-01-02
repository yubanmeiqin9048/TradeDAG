from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config
from tradedag_sdk.types import PositionKey, Problem, Security, Side

from tradedag.backtest.risk import BacktestRisk
from tradedag.formula.models import FormulaSnapshot
from tradedag.kernel.types import HistoricalApproximations
from tradedag.sources.models import HistoricalSourceCoverage
from tradedag.trading.models import (
    BacktestFineFallback,
    BacktestMatchingConfig,
    BacktestMatchingMode,
    BacktestSlippageMode,
    BookedFill,
    ExecutionStats,
    FeeRule,
    FeeStats,
    FillRecord,
    Order,
    OverviewDistributions,
    Plan,
    Position,
    TradeStats,
    TradingEnvironment,
)
from tradedag.watchlist.models import WatchlistDiff
from tradedag.workflow.models import Graph, NodeResult, Run, TracePlanningSkip

type ReplayTriggerKind = Literal["daily", "interval", "manual", "order_event", "watchlist_event"]
type ApproximationKey = Literal["book_pricing", "static_facts", "non_pit_sources"]
type ReplayCancelOutcome = Literal["confirmed", "deferred_after_auction", "already_requested", "rejected"]
type ReplayRunStatus = Literal["succeeded", "partial", "failed", "timed_out", "interrupted"]
type UnsettledHoldingStatus = Literal["suspended", "delisted", "no_subsequent_data"]
type HoldingValuationStatus = Literal["normal", "suspended", "delisted", "no_subsequent_data"]
type BacktestTaskStatus = Literal["queued", "running", "completed", "cancelled", "failed", "interrupted"]
type BacktestReportOrigin = Literal["formal", "canvas_replay"]
type BacktestTraceDetailState = Literal["available", "summary_only"]
type BacktestReportSortKey = Literal[
    "created_at",
    "start_date",
    "total_return",
    "cagr",
    "max_drawdown",
    "sharpe_ratio",
    "ending_equity",
]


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
    base_position_limit_pct: Annotated[
        Decimal | None,
        Field(
            default=None,
            ge=0,
            le=1,
            description="覆写回测单元持久基准总仓位比例上限（0 <= pct <= 1）；为空时继承原单元持久基准上限",
        ),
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
    base_position_limit_pct: Annotated[
        Decimal,
        Field(
            default=Decimal(1),
            ge=0,
            le=1,
            description="锁定的回测单元持久基准总仓位比例上限（0 <= pct <= 1，默认继承原单元持久基准，绝不带入现实当日临时覆盖）",
        ),
    ] = Decimal(1)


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


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDiagnosticCount:
    """
    回测规划跳过原因或数据异常原因的聚合计数条目。
    """

    reason: Annotated[str, Field(description="跳过或数据异常原因说明")]
    count: Annotated[int, Field(ge=1, description="出现次数")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestIssueImpact:
    """
    同一根因在一个下游节点造成的跳过或阻断，保留节点自身的失败说明。
    """

    node_id: Annotated[str, Field(description="下游节点标识")]
    node_name: Annotated[str, Field(description="下游节点在锁定修订中的名称")]
    status: Annotated[str, Field(description="下游节点的实际状态，blocked 表示受上游阻断")]
    reason: Annotated[str, Field(description="下游影响或失败原因")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestIssueSample:
    """
    释放普通逐股明细前提取的根因样本，可按轮次标识定位原始摘要。
    """

    run_id: Annotated[str, Field(description="轮次标识")]
    sequence: Annotated[int, Field(ge=1, description="轮次在报告中的全局顺序，从 1 开始")]
    trading_date: Annotated[date, Field(description="轮次所属交易日")]
    security: Annotated[Security | None, Field(description="涉及证券，公共问题为空")]
    affected_node_count: Annotated[int, Field(ge=0, description="该根因在本轮影响的下游节点数，含阻断")]
    impacts: Annotated[tuple[BacktestIssueImpact, ...], Field(description="至多六个下游节点，优先保留失败与阻断原因")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestIssueGroup:
    """
    按工作流、源节点、公式输出、问题代码、字段及原因汇总根因和下游传播次数。
    """

    workflow_id: Annotated[str, Field(description="问题源节点所属工作流标识")]
    source_node_id: Annotated[str, Field(description="问题源节点标识")]
    source_node_name: Annotated[str, Field(description="问题源节点在锁定修订中的名称")]
    code: Annotated[str, Field(description="问题代码或异常节点状态")]
    field: Annotated[str | None, Field(description="缺失或异常字段标识，未提供时为空")]
    formula_id: Annotated[str | None, Field(description="发生问题的公式标识")]
    output: Annotated[str | None, Field(description="发生问题的公式输出")]
    function: Annotated[str | None, Field(description="发生问题的公式函数")]
    reason: Annotated[str, Field(description="根因说明")]
    root_count: Annotated[int, Field(ge=1, description="同轮同证券只计一次的根因次数")]
    propagation_count: Annotated[int, Field(ge=0, description="各根因实际造成的下游跳过次数，同一节点同一证券只计一次")]
    affected_day_count: Annotated[int, Field(ge=0, description="本组涉及的交易日数")]
    affected_security_count: Annotated[int, Field(ge=0, description="本组涉及的不同证券数")]
    blocked_node_count: Annotated[int, Field(ge=0, description="本组关联的上游阻断次数，按轮次和节点去重")]
    replace_failure_count: Annotated[int, Field(ge=0, description="本组关联的股票池覆盖执行失败次数，按轮次和节点去重")]
    samples: Annotated[tuple[BacktestIssueSample, ...], Field(description="至多十个轮次与证券样本")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDataIssues:
    """
    全区间根因和传播次数，分组与样本截断不影响总数。
    """

    root_count: Annotated[int, Field(ge=0, description="按轮次、源节点、证券、字段与问题去重的根因总数")]
    propagation_count: Annotated[
        int, Field(ge=0, description="全部根因实际造成的下游成员跳过次数，同一根因在同一节点多个出口只计一次")
    ]
    affected_day_count: Annotated[int, Field(ge=0, description="全部根因涉及的交易日数")]
    affected_security_count: Annotated[int, Field(ge=0, description="全部根因涉及的不同证券数")]
    blocked_node_count: Annotated[int, Field(ge=0, description="因上游阻断未执行的节点次数，按轮次和节点去重")]
    replace_failure_count: Annotated[int, Field(ge=0, description="股票池覆盖执行失败次数，按轮次和节点去重")]
    groups: Annotated[tuple[BacktestIssueGroup, ...], Field(description="根因次数排名前二十的分组与可追溯样本")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestEntryActivity:
    """
    每个工作流触发入口的全量轮次与交易规划统计，含仅保留摘要的轮次。
    """

    workflow_id: Annotated[str, Field(description="工作流标识")]
    workflow_name: Annotated[str, Field(description="工作流名称")]
    entry_id: Annotated[str, Field(description="入口节点标识")]
    entry_name: Annotated[str, Field(description="入口名称")]
    runs: Annotated[int, Field(description="触发轮数")]
    timeouts: Annotated[int, Field(description="超时轮数")]
    plans: Annotated[int, Field(description="生成的计划数")]
    skips: Annotated[int, Field(description="规划跳过意图数")]
    skip_runs: Annotated[int, Field(ge=0, description="有规划跳过的轮数，同一轮跳过多条意图只计一次")]
    submitted: Annotated[int, Field(description="已提交原单数")]
    detail_runs: Annotated[int, Field(description="保留逐股明细的轮数")]
    skip_reasons: Annotated[tuple[BacktestDiagnosticCount, ...], Field(description="该入口规划跳过原因前 20 名")]


type BacktestDecisionCategory = Literal["planning", "limits", "changes", "blocked"]
type BacktestDecisionKind = Literal["skip", "blocked", "today", "persistent", "reset"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDecision:
    """
    一次规划跳过或生效仓位调整。单日上限到期时关联前一交易日的来源轮次。
    """

    trading_date: Annotated[date, Field(description="事件生效的交易日")]
    kind: Annotated[BacktestDecisionKind, Field(description="一般跳过、仓位拦截、当日调整、长期调整或到期恢复")]
    unit_id: Annotated[str, Field(description="目标交易单元标识")]
    source: Annotated[BacktestRoundSummary, Field(description="产生裁决的轮次摘要")]
    node_id: Annotated[str, Field(description="产生裁决的节点标识")]
    reason: Annotated[str, Field(description="规划跳过原因或仓位变动说明")]
    security: Annotated[Security | None, Field(description="被跳过的目标证券，仓位调整为空")]
    previous_limit: Annotated[Decimal | None, Field(description="变更前的生效仓位上限，规划跳过为空")]
    applied_limit: Annotated[Decimal | None, Field(description="变更后的生效仓位上限，规划跳过为空")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestAssumptionsSummary:
    """
    回测与画布回放假设及数据质量汇总：披露近似开关使用计数、亚分钟合并、远期分时包络、分钟级分笔插值日、分笔降级、停牌退市警示及跳过/数据异常统计。
    """

    approximations: Annotated[HistoricalApproximations, Field(description="本次运行锁定的历史近似开关配置")]
    source_coverage: Annotated[
        tuple[HistoricalSourceCoverage, ...], Field(description="按插件与策略汇总的来源节点读取次数，含重试与缓存命中")
    ]
    used_approximations: Annotated[
        tuple[ApproximationKey, ...],
        Field(description="运行期间实际触发过的历史近似标识列表"),
    ] = ()
    book_pricing_count: Annotated[int, Field(ge=0, description="盘口档位定价近似实际触发次数")] = 0
    static_facts_count: Annotated[int, Field(ge=0, description="静态板块/行业、ST 与场内 ETF 属性近似实际触发次数")] = 0
    non_pit_sources_count: Annotated[int, Field(ge=0, description="非时点选股目录近似实际触发次数")] = 0
    unknown_listing_count: Annotated[int, Field(ge=0, description="近似目录保留的上市日期未知证券数（去重）")] = 0
    coalesced_triggers: Annotated[
        tuple[CoalescedTriggerNotice, ...],
        Field(description="被自动合并为每分钟至多触发 1 次的亚分钟间隔入口列表"),
    ] = ()
    tick_series_days: Annotated[
        tuple[date, ...],
        Field(description="使用远期 240 点历史分时包络替代原生 1 分钟 OHLC K 线的交易日列表"),
    ] = ()
    minute_precision_trade_days: Annotated[
        tuple[date, ...],
        Field(description="精细模式将分钟级历史分笔按桶内成交序号插值秒级时点的交易日列表"),
    ] = ()
    entry_activity: Annotated[
        tuple[BacktestEntryActivity, ...], Field(description="全报告按触发入口统计的执行情况")
    ] = ()
    strict_rejections: Annotated[int, Field(ge=0, description="严格模式因缺少分笔被拒绝的原单数")] = 0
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
    planning_skip_count: Annotated[
        int,
        Field(ge=0, description="全部轮次中被规划器跳过的交易意图总条数"),
    ] = 0
    planning_skip_reasons: Annotated[
        tuple[BacktestDiagnosticCount, ...],
        Field(description="规划跳过原因 Top 20 聚合计数（按次数降序、原因升序）"),
    ] = ()
    incomputable_node_count: Annotated[
        int,
        Field(ge=0, description="全部轮次中处于不可计算、读取失败、超时、失败状态或存在跳过成员的节点结果数"),
    ] = 0
    data_issue_reasons: Annotated[
        tuple[BacktestDiagnosticCount, ...],
        Field(description="数据问题原因 Top 20，按根因去重"),
    ] = ()
    data_issues: Annotated[BacktestDataIssues | None, Field(description="全区间数据问题的根因、传播计数和轮次样本")] = (
        None
    )


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestLotMatch:
    """
    卖出成交在账本中实际消耗的买入批次，数量已含送转，成本按实际移除金额记录。
    """

    buy_fill_id: Annotated[str | None, Field(description="对应买入成交标识")]
    buy_workflow_id: Annotated[str | None, Field(description="买入工作流标识")]
    buy_run_id: Annotated[str | None, Field(description="买入工作流轮次标识")]
    buy_node_id: Annotated[str | None, Field(description="买入主节点标识")]
    buy_date: Annotated[date, Field(description="买入交易日")]
    buy_at: Annotated[datetime | None, Field(description="买入虚拟成交时间")]
    held_days: Annotated[int, Field(ge=0, description="持有交易日数，买入当日为零")]
    shares: Annotated[int, Field(gt=0, description="本次卖出消耗的批次数量")]
    cost: Annotated[Decimal, Field(description="本次移除的含费买入成本（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestFillRecord(FillRecord):
    """
    历史成交及执行时由账本确认的 FIFO 成本和买入批次。
    """

    realized_pnl: Annotated[Decimal | None, Field(description="扣除双边费用的卖出成交净盈亏，买入为空（元）")]
    cost_removed: Annotated[Decimal, Field(description="卖出移除的含费总成本，买入为零（元）")]
    matches: Annotated[tuple[BacktestLotMatch, ...], Field(description="按消耗顺序排列的买入批次，买入时为空")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestExposure:
    """
    组合按市场与代码合并证券，全部占比以该视角的日终总资产为分母。
    """

    position_ratio: Annotated[Decimal | None, Field(description="持仓市值占总资产比例")]
    largest_ratio: Annotated[Decimal | None, Field(description="最大单只证券市值占总资产比例")]
    top_three_ratio: Annotated[Decimal | None, Field(description="前三大证券合计市值占总资产比例")]
    restricted_value: Annotated[Decimal, Field(description="收盘时尚不可卖的持仓市值（元）")]
    position_limit: Annotated[Decimal | None, Field(description="该单元当日收盘时生效的总仓位上限，组合为空")]
    base_position_limit: Annotated[Decimal | None, Field(description="单元当日收盘时的持久基准仓位上限，组合为空")]
    restricted_stocks: Annotated[int, Field(ge=0, description="日终不可卖股票股数")]
    restricted_etfs: Annotated[int, Field(ge=0, description="日终不可卖 ETF 份数")]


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
    daily_return: Annotated[Decimal, Field(description="当日收益率比例（0..1 口径，如 0.0125 表示 +1.25%）")]
    holding_count: Annotated[int, Field(ge=0, description="日终持有的不同证券只数")]
    exposure: Annotated[BacktestExposure, Field(description="按证券合并的日终仓位与集中度")]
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
    return_rate: Annotated[Decimal, Field(description="期末持仓收益率比例（0..1 口径）")]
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
    total_return: Annotated[Decimal, Field(description="区间累计收益率比例（0..1 口径，如 0.0520 表示 +5.20%）")]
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
    回测与画布回放中撤单节点针对在途委托发起的撤单执行记录（旧报告可含禁撤窗口顺延记录）。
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
            description="撤单结果为 confirmed 立即撤除或 rejected 拒绝，旧报告还可包含 deferred_after_auction、already_requested"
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
    total_return: Annotated[Decimal, Field(description="组合区间累计收益率比例（0..1 口径）")]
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
    fills: Annotated[tuple[BacktestFillRecord, ...], Field(description="沙箱内产生的全部已入账成交记录")] = ()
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


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CanvasReplayCancelResult:
    """
    协作取消在途画布回放执行的确认回执。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    session_id: Annotated[str | None, Field(default=None, description="可选指定的目标画布回放会话标识")] = None
    cancelled: Annotated[bool, Field(default=False, description="发出取消信号时是否存在匹配的在途画布回放执行")] = False


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestWorkflowSelection:
    """
    正式历史回测或配置预览中选定的单张工作流及其可选固定修订标识。
    """

    workflow_id: Annotated[str, Field(min_length=1, description="已保存交易工作流标识")]
    revision_id: Annotated[
        str | None,
        Field(default=None, description="可选固定的工作流修订标识；省略时自动锁定该工作流最新已保存修订"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestManualEntryPreview:
    """
    所选工作流中已启用的手动触发入口摘要，供前端配置每日模拟触发时刻。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    workflow_name: Annotated[str, Field(description="所属工作流展示名称")]
    entry_id: Annotated[str, Field(description="手动触发入口节点标识")]
    entry_name: Annotated[str, Field(description="手动触发入口展示名称")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestWorkflowPreview:
    """
    回测新建表单预览中单张入选工作流的修订、触发器数量、亚分钟合并与非时点选股提示。
    """

    workflow_id: Annotated[str, Field(description="工作流标识")]
    workflow_name: Annotated[str, Field(description="工作流展示名称")]
    revision_id: Annotated[str, Field(description="将锁定的工作流修订标识")]
    trigger_count: Annotated[int, Field(ge=0, description="图内已启用触发入口总数")]
    auto_trigger_count: Annotated[int, Field(ge=0, description="无需人工指定时刻即可在回测运行的非手动触发入口数")]
    coalesced_triggers: Annotated[
        tuple[CoalescedTriggerNotice, ...],
        Field(description="本工作流内将被自动合并为 60 秒步长的亚分钟间隔触发入口"),
    ] = ()
    non_pit_strategies: Annotated[
        tuple[str, ...],
        Field(description="本工作流引用的非历史时点外部选股策略标识（需开启非时点选股目录近似）"),
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestConfigPreview:
    """
    新建多工作流回测前置预览：汇总关联回测单元默认资金与费用规则、手动触发入口及静态校验问题。
    """

    workflows: Annotated[tuple[BacktestWorkflowPreview, ...], Field(description="按选择顺序排列的工作流预览列表")]
    units: Annotated[tuple[BacktestUnitConfig, ...], Field(description="跨全部所选工作流去重提取的回测单元默认配置")]
    manual_entries: Annotated[
        tuple[BacktestManualEntryPreview, ...],
        Field(description="跨全部所选工作流提取的已启用手动触发入口列表"),
    ]
    has_auto_triggers: Annotated[
        bool,
        Field(description="所选工作流是否至少包含一个自动触发入口（为 False 时必须为手动入口配置模拟触发时刻）"),
    ]
    issues: Annotated[tuple[Problem, ...], Field(description="所选工作流静态图结构或引用校验发现的问题列表")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class LockedBacktestWorkflowMeta:
    """
    回测报告锁定的单张工作流身份、名称与修订来源元数据。
    """

    workflow_id: Annotated[str, Field(description="工作流标识")]
    workflow_name: Annotated[str, Field(description="回测启动瞬间锁定的工作流名称")]
    revision_id: Annotated[str, Field(description="锁定的工作流修订或草稿底稿标识")]
    source_kind: Annotated[
        Literal["revision", "draft"],
        Field(description="图配置来源：revision 正式修订，draft 画布回放转存草稿"),
    ] = "revision"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class LockedBacktestWorkflowSnapshot:
    """
    回测报告持久化保存的单张工作流完整冻结图快照。
    """

    workflow_id: Annotated[str, Field(description="工作流标识")]
    workflow_name: Annotated[str, Field(description="锁定的工作流名称")]
    revision_id: Annotated[str, Field(description="锁定的工作流修订或草稿底稿标识")]
    source_kind: Annotated[Literal["revision", "draft"], Field(description="图配置来源")]
    graph: Annotated[Graph, Field(description="深拷贝冻结的完整工作流画布图")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class LockedBacktestConfig:
    """
    回测启动瞬间深拷贝锁定的完整配置快照；后续编辑工作流、公式或交易单元不会改变历史回测报告。
    """

    workflows: Annotated[tuple[LockedBacktestWorkflowMeta, ...], Field(description="锁定的工作流修订列表")]
    formula_snapshots: Annotated[tuple[FormulaSnapshot, ...], Field(description="锁定的全部轮次公式快照列表")]
    units: Annotated[tuple[BacktestUnitConfig, ...], Field(description="锁定的回测单元本金、风控上限与费用规则列表")]
    manual_schedules: Annotated[
        dict[str, tuple[str, ...]],
        Field(description="按 workflow_id:entry_id 记录的手动触发入口每日模拟触发时刻"),
    ]
    matching: Annotated[BacktestMatchingConfig, Field(description="锁定的撮合模式、滑点、量比上限与缺分笔策略")]
    approximations: Annotated[HistoricalApproximations, Field(description="锁定的历史近似开关配置")]
    benchmark_security: Annotated[Security, Field(description="创建报告时选定的默认对比基准指数或场内 ETF")]
    retain_all_node_traces: Annotated[
        bool,
        Field(description="是否开启全量无交易动作轮次的逐股中间节点追踪明细落盘"),
    ] = False


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestTaskProgress:
    """
    异步回测任务推进进度摘要；在任务运行中实时更新并在取消或异常重启中断后完整保留。
    """

    current_trading_date: Annotated[date | None, Field(description="当前正在推进或最近完成的虚拟交易日")] = None
    completed_days: Annotated[int, Field(ge=0, description="已完成推进的交易日数")] = 0
    total_days: Annotated[int, Field(ge=0, description="回测区间内总交易日数")] = 0
    progress: Annotated[Decimal, Field(ge=0, le=1, description="完成交易日进度比例（0.0000 至 1.0000）")] = Decimal(
        "0.0000"
    )
    run_count: Annotated[int, Field(ge=0, description="已执行的工作流触发轮次总数")] = 0
    trade_action_run_count: Annotated[int, Field(ge=0, description="已产生交易计划、委托或撤单动作的轮次数")] = 0
    order_count: Annotated[int, Field(ge=0, description="已提交的回测委托总笔数")] = 0
    fill_count: Annotated[int, Field(ge=0, description="已撮合入账的回测成交总笔数")] = 0


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestCashFlow:
    """
    逐日现金收支，成交额均为扣费前正数，余额按实际账本核对。
    """

    opening_cash: Annotated[Decimal, Field(description="日初现金（元）")]
    purchases: Annotated[Decimal, Field(description="当日买入额（元）")]
    sales: Annotated[Decimal, Field(description="当日卖出额（元）")]
    dividends: Annotated[Decimal, Field(description="当日到账现金分红（元）")]
    difference: Annotated[Decimal, Field(description="日终现金减按收支复算的现金（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestEquityPoint:
    """
    组合汇总或单个回测单元在单个交易日收盘后的净值、基准净值与水下回撤曲线节点。
    """

    trading_date: Annotated[date, Field(description="历史交易日")]
    cash: Annotated[Decimal, Field(description="日终现金余额（元）")]
    market_value: Annotated[Decimal, Field(description="日终持仓总市值（元）")]
    total_equity: Annotated[Decimal, Field(description="日终总资产（元）")]
    nav: Annotated[Decimal, Field(description="以初始本金归一为 1.0 起步的日终单位净值")]
    benchmark_nav: Annotated[
        Decimal | None,
        Field(description="以首日有效昨收（缺失取首日开盘或首日收盘）归一为 1.0 的对比基准净值；缺基准行情时为空"),
    ]
    cash_flow: Annotated[BacktestCashFlow, Field(description="该日现金流水核对")]
    drawdown: Annotated[Decimal, Field(le=0, description="当日水下回撤比例（nav / 历史峰值净值 - 1，<= 0）")]
    daily_pnl: Annotated[Decimal, Field(description="当日总资产变动盈亏（元）")]
    daily_return: Annotated[Decimal, Field(description="当日收益率比例（0..1 口径，如 0.0125 表示 +1.25%）")]
    holding_count: Annotated[int, Field(ge=0, description="日终持有的不同证券只数")]
    exposure: Annotated[BacktestExposure, Field(description="按证券合并的日终仓位与集中度")]
    order_count: Annotated[int, Field(ge=0, description="当日提交委托笔数")]
    fill_count: Annotated[int, Field(ge=0, description="当日成交笔数")]
    turnover_amount: Annotated[Decimal, Field(description="当日买卖双边成交总额（元）")]
    fee_amount: Annotated[Decimal, Field(description="当日发生交易总费用（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestMetrics:
    """
    组合汇总与单个回测单元统一计算的核心收益、风险、回撤、胜率盈亏比、换手率与分项交易费用指标。
    比例类指标均以 1.0 为 100% 基准（如 0.15 表示 +15%）。
    """

    total_return: Annotated[Decimal, Field(description="累计收益率比例（期末净值 - 1）")]
    cagr: Annotated[
        Decimal | None,
        Field(
            description="250 交易日复利年化收益率比例（nav_end ** (250 / N) - 1）；交易日数 N < 2 或期末净值非正时为空"
        ),
    ]
    benchmark_total_return: Annotated[
        Decimal | None,
        Field(description="对比基准区间累计收益率比例（基准期末净值 - 1）；基准行情不可用时为空"),
    ]
    excess_return: Annotated[
        Decimal | None,
        Field(description="相对对比基准的累计超额收益率比例（累计收益率 - 基准累计收益率）；基准不可用时为空"),
    ]
    max_drawdown: Annotated[Decimal, Field(ge=0, description="最大回撤幅度比例（非负，如 0.12 表示最大回撤 12%）")]
    max_drawdown_peak_date: Annotated[date | None, Field(description="最大回撤起始峰值交易日；无回撤时为空")] = None
    max_drawdown_trough_date: Annotated[date | None, Field(description="最大回撤最低谷底交易日；无回撤时为空")] = None
    max_drawdown_recovery_date: Annotated[
        date | None,
        Field(description="最大回撤创新高修复交易日；尚未修复或无回撤时为空"),
    ] = None
    sharpe_ratio: Annotated[
        Decimal | None,
        Field(description="日收益率夏普比率（无风险年化利率 0%，样本标准差 × sqrt(250)）；N < 2 或标准差为 0 时为空"),
    ] = None
    calmar_ratio: Annotated[
        Decimal | None,
        Field(description="卡玛比率（250 交易日年化收益率 / 最大回撤）；CAGR 为空或最大回撤为 0 时为空"),
    ] = None
    daily_win_rate: Annotated[
        Decimal | None,
        Field(description="日胜率比例（正收益交易日数 / 有持仓或有交易的活动交易日数）；无活动交易日时为空"),
    ] = None
    active_trading_days: Annotated[int, Field(ge=0, description="有持仓或有成交的活动交易日数")] = 0
    positive_trading_days: Annotated[int, Field(ge=0, description="当日盈亏大于 0 的活动交易日数")] = 0
    trade_win_rate: Annotated[
        Decimal | None,
        Field(description="盈利卖出原单数除以有成交卖出原单数，按 FIFO 逐笔扣费后归并；无样本时为空"),
    ] = None
    profit_loss_ratio: Annotated[
        Decimal | None,
        Field(description="按卖出原单核算的双边扣费后盈亏比（单笔均盈 / 单笔均亏绝对值）；缺盈利或亏损样本时为空"),
    ] = None
    closed_trade_count: Annotated[int, Field(ge=0, description="有成交的卖出原单数")] = 0
    win_trade_count: Annotated[int, Field(ge=0, description="双边扣费后净盈利大于 0 的已平仓笔数")] = 0
    loss_trade_count: Annotated[int, Field(ge=0, description="双边扣费后净盈利小于 0 的已平仓笔数")] = 0
    annualized_turnover: Annotated[
        Decimal,
        Field(ge=0, description="年化换手率倍数（((累计买额 + 累计卖额) / 2 / 日均总资产) × (250 / N)）"),
    ] = Decimal(0)
    total_fees: Annotated[Decimal, Field(ge=0, description="区间累计交易总费用（元）")] = Decimal("0.00")
    commission_fees: Annotated[
        Decimal, Field(ge=0, description="区间累计交易佣金（元，含普通股票与场内 ETF 佣金）")
    ] = Decimal("0.00")
    stamp_tax_fees: Annotated[Decimal, Field(ge=0, description="区间累计卖出印花税（元，场内 ETF 为 0）")] = Decimal(
        "0.00"
    )
    transfer_fees: Annotated[Decimal, Field(ge=0, description="区间累计双向过户费（元，场内 ETF 为 0）")] = Decimal(
        "0.00"
    )
    total_cash_dividend: Annotated[Decimal, Field(ge=0, description="区间累计除权现金分红入账总额（元）")] = Decimal(
        "0.00"
    )
    sortino_ratio: Annotated[
        Decimal | None,
        Field(description="日收益率索提诺比率（目标收益率 0%，全样本下行偏差 × sqrt(250)）；N < 2 或无下行波动时为空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestOrderGroup:
    """
    一个工作流主交易节点在单一方向的原单执行统计。
    """

    workflow_id: Annotated[str, Field(description="来源工作流标识")]
    workflow_name: Annotated[str, Field(description="工作流名称")]
    node_id: Annotated[str, Field(description="主交易节点标识")]
    side: Annotated[Side, Field(description="买卖方向")]
    rejected: Annotated[int, Field(description="被拒绝或未发的原单数，可能与零成交重叠")]
    execution: Annotated[ExecutionStats, Field(description="该节点和方向的原单执行统计")]
    node_name: Annotated[str, Field(description="主交易节点展示名称，未知时回退节点标识")] = ""
    realized: Annotated[
        TradeStats | None,
        Field(
            description="卖出节点按有成交卖出原单归并、买入节点按已平仓买入成交归并的已实现扣费盈亏统计；无已平仓样本时为空"
        ),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestNodeContribution:
    """
    区间内按工作流主交易节点与方向汇总的已实现扣费盈亏与收益贡献统计。
    """

    workflow_id: Annotated[str, Field(description="来源工作流标识")]
    workflow_name: Annotated[str, Field(description="来源工作流展示名称")]
    node_id: Annotated[str, Field(description="主交易节点标识")]
    node_name: Annotated[str, Field(description="主交易节点展示名称，未知时回退节点标识")]
    side: Annotated[Side, Field(description="节点角色方向：buy 表示开仓节点归因，sell 表示平仓节点归因")]
    stats: Annotated[TradeStats, Field(description="该节点已平仓样本的扣费盈亏、胜率与持有时长统计")]
    cost_removed: Annotated[Decimal, Field(description="该节点对应已平仓样本的含费买入成本合计（元）")]
    contribution: Annotated[Decimal | None, Field(description="已实现净盈亏占选定视角区间期初总资产的比例")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestAssetFees:
    """
    按品种统计的双边显性费用，佣金按每张原单累计成交额结算。
    """

    asset: Annotated[Literal["stock", "etf"], Field(description="证券品种")]
    fees: Annotated[FeeStats, Field(description="该品种费用与最低佣金影响")]
    commission: Annotated[Decimal, Field(description="佣金合计（元）")]
    stamp_tax: Annotated[Decimal, Field(description="卖出印花税合计（元）")]
    transfer: Annotated[Decimal, Field(description="过户费合计（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestSubmissionPeriod:
    """
    按委托提交的北京时间分组，统计归属于这些原单的全部成交金额。
    """

    label: Annotated[str, Field(description="委托提交时段")]
    execution: Annotated[ExecutionStats, Field(description="原单成交统计")]
    turnover: Annotated[Decimal, Field(description="该时段提交的原单最终双边成交额（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestPositionCycle:
    """
    单元内一只证券从空仓买入至清仓或回测期末的连续持仓，加仓和部分卖出均延续原周期。
    """

    position: Annotated[PositionKey, Field(description="周期所属的回测单元和证券")]
    unit_name: Annotated[str, Field(description="回测单元名称")]
    opened_at: Annotated[datetime | date, Field(description="首次买入成交时刻，缺少时刻时取成交日")]
    closed_at: Annotated[datetime | date | None, Field(description="清仓成交时刻，缺少时刻时取成交日，持有中为空")]
    held_days: Annotated[int, Field(ge=0, description="从开仓次日至清仓日或期末的交易日数")]
    bought_shares: Annotated[int, Field(description="累计买入数量，不含送转")]
    added_shares: Annotated[int, Field(description="实际入账的送转数量")]
    sold_shares: Annotated[int, Field(description="累计卖出数量，含卖出的送转份额")]
    remaining_shares: Annotated[int, Field(ge=0, description="周期剩余数量，已清仓为零")]
    buy_fees: Annotated[Decimal, Field(description="全部买入成交费用（元）")]
    sell_fees: Annotated[Decimal, Field(description="全部卖出成交费用（元）")]
    dividends: Annotated[Decimal, Field(description="已入账现金分红（元）")]
    net_pnl: Annotated[Decimal, Field(description="卖出已实现净盈亏加现金分红，持有中仅计已实现部分（元）")]
    return_rate: Annotated[Decimal | None, Field(description="已结束周期净收益占累计含费买入成本的比例，持有中为空")]
    open_run_id: Annotated[str | None, Field(description="首次买入成交所属工作流轮次标识")] = None
    open_node_id: Annotated[str | None, Field(description="首次买入成交所属主交易节点标识")] = None
    close_run_id: Annotated[str | None, Field(description="清仓卖出成交所属工作流轮次标识，持有中为空")] = None
    close_node_id: Annotated[str | None, Field(description="清仓卖出成交所属主交易节点标识，持有中为空")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestSecurityExecution:
    """
    按市场和证券代码合并所选视角下的同一证券原单。
    """

    security: Annotated[Security, Field(description="委托证券")]
    execution: Annotated[ExecutionStats, Field(description="该证券的原单成交统计")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestPositionCycles:
    """
    持仓周期明细与按实际清仓顺序统计的完整周期绩效。
    """

    stats: Annotated[TradeStats, Field(description="仅统计已结束周期，净收益含现金分红")]
    closed: Annotated[tuple[BacktestPositionCycle, ...], Field(description="已结束周期，按清仓入账顺序倒序排列")]
    holding: Annotated[tuple[BacktestPositionCycle, ...], Field(description="持有中周期，按开仓入账顺序倒序排列")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestImpedimentGroup:
    """
    每张最终有未成交余量的原单只计入末次阻因，缺乏证据的原单单列。
    """

    reason: Annotated[str | None, Field(description="末次撮合阻因，缺乏有效证据时为空")]
    order_count: Annotated[int, Field(ge=1, description="有未成交余量的原单数，含部分成交")]
    partial_count: Annotated[int, Field(ge=0, description="其中部分成交的原单数")]
    unfilled_shares: Annotated[int, Field(ge=1, description="原委托数量减去累计成交数量之和（股或份）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestTradingAnalysis:
    """
    单元或组合的原单与成交表现、费用、交易分布和日终仓位摘要。
    """

    orders: Annotated[TradeStats, Field(description="卖出原单绩效")]
    fills: Annotated[TradeStats, Field(description="逐笔卖出成交绩效")]
    position_cycles: Annotated[BacktestPositionCycles | None, Field(description="从空仓起步的持仓周期，承接前期时为空")]
    distributions: Annotated[OverviewDistributions, Field(description="收益率、持有交易日、买入时段和星期分布")]
    fees: Annotated[FeeStats, Field(description="成交费用与最低佣金影响")]
    execution: Annotated[ExecutionStats, Field(description="所有已提交原单的成交统计")]
    execution_by_security: Annotated[
        tuple[BacktestSecurityExecution, ...], Field(description="按证券汇总的原单成交统计")
    ]
    execution_by_asset: Annotated[
        dict[Literal["stock", "etf"], ExecutionStats], Field(description="按普通股票和场内 ETF 汇总的原单成交统计")
    ]
    impediments: Annotated[
        tuple[BacktestImpedimentGroup, ...], Field(description="按最终有未成交余量的原单数降序排列的末次阻因")
    ]
    asset_fees: Annotated[tuple[BacktestAssetFees, ...], Field(description="普通股票与场内 ETF 的费用明细")]
    sessions: Annotated[tuple[BacktestSubmissionPeriod, ...], Field(description="按原单提交时段统计的执行结果")]
    nodes: Annotated[tuple[BacktestOrderGroup, ...], Field(description="按工作流、主交易节点和方向分组的执行统计")]
    average_position: Annotated[Decimal | None, Field(description="日终仓位均值，含空仓日")]
    maximum_position: Annotated[Decimal | None, Field(description="最高日终仓位")]
    cash_days: Annotated[int, Field(description="日终无持仓的交易日数")]
    unsettled_ratio: Annotated[Decimal | None, Field(description="期末异常估值持仓占总资产比例")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestContribution:
    """
    区间净贡献等于已实现盈亏、浮盈亏变动和现金分红之和，佣金税费已计入盈亏。
    """

    unit_id: Annotated[str | None, Field(description="按单元汇总时的单元标识")]
    security: Annotated[Security | None, Field(description="按证券汇总时的证券")]
    realized_pnl: Annotated[Decimal, Field(description="区间卖出已实现净盈亏（元）")]
    unrealized_change: Annotated[Decimal, Field(description="期末浮动盈亏减期初浮动盈亏（元）")]
    dividends: Annotated[Decimal, Field(description="现金分红（元）")]
    fees: Annotated[Decimal, Field(description="双边交易费用（元）")]
    turnover: Annotated[Decimal, Field(description="买入与卖出成交总额（元）")]
    total_pnl: Annotated[Decimal, Field(description="区间净贡献（元）")]
    contribution: Annotated[Decimal | None, Field(description="净贡献占选定视角区间期初总资产的比例")]
    ending_value: Annotated[Decimal, Field(description="期末持仓市值（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestAttribution:
    """
    区间首日开盘前至末日收盘的组合或单元收益归因。
    """

    start_date: Annotated[date, Field(description="首个交易日（含）")]
    end_date: Annotated[date, Field(description="末个交易日（含）")]
    opening_equity: Annotated[Decimal, Field(description="期初资产（元）")]
    total_pnl: Annotated[Decimal, Field(description="期末资产减期初资产（元）")]
    by_asset: Annotated[
        dict[Literal["stock", "etf"], BacktestContribution], Field(description="按证券品种汇总的净贡献")
    ]
    by_unit: Annotated[tuple[BacktestContribution, ...], Field(description="按单元的净贡献排行")]
    by_security: Annotated[tuple[BacktestContribution, ...], Field(description="合并同一证券后的净贡献排行")]
    positive_security_count: Annotated[int, Field(ge=0, description="区间净贡献大于零的证券只数")] = 0
    negative_security_count: Annotated[int, Field(ge=0, description="区间净贡献小于零的证券只数")] = 0
    ex_top_one_pnl: Annotated[
        Decimal, Field(description="剔除净贡献最高一只盈利证券后的区间盈亏（元）；无盈利证券时等于区间总盈亏")
    ] = Decimal("0.00")
    ex_top_one_return: Annotated[
        Decimal | None, Field(description="剔除净贡献最高一只盈利证券后的区间盈亏占期初资产比例")
    ] = None
    ex_top_three_pnl: Annotated[
        Decimal, Field(description="剔除净贡献最高前三只盈利证券后的区间盈亏（元）；无盈利证券时等于区间总盈亏")
    ] = Decimal("0.00")
    ex_top_three_return: Annotated[
        Decimal | None, Field(description="剔除净贡献最高前三只盈利证券后的区间盈亏占期初资产比例")
    ] = None
    by_node: Annotated[
        tuple[BacktestNodeContribution, ...],
        Field(description="区间内卖出平仓按开仓节点与卖出节点汇总的已实现盈亏排行"),
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestScopePerformance:
    """
    组合汇总（`scope_id = "portfolio"`）或单个回测单元的完整净值曲线、核心绩效指标与期末持仓快照。
    """

    scope_id: Annotated[str, Field(description="视角标识：portfolio 表示组合汇总，其余为对应回测单元 unit_id")]
    name: Annotated[str, Field(description="视角展示名称（组合汇总或回测单元名称）")]
    initial_capital: Annotated[Decimal, Field(description="起始本金（元；组合汇总为全部回测单元起始本金之和）")]
    ending_cash: Annotated[Decimal, Field(description="期末现金余额（元）")]
    ending_market_value: Annotated[Decimal, Field(description="期末持仓总市值（元）")]
    ending_equity: Annotated[Decimal, Field(description="期末总资产（元）")]
    ending_nav: Annotated[Decimal, Field(description="期末单位净值（以 1.0 起步）")]
    order_count: Annotated[int, Field(ge=0, description="区间累计提交委托笔数")]
    fill_count: Annotated[int, Field(ge=0, description="区间累计成交笔数")]
    cancelled_order_count: Annotated[int, Field(ge=0, description="区间含已撤余量的终结委托笔数")]
    dividend_count: Annotated[int, Field(ge=0, description="区间除权派息与送转股结算笔数")]
    metrics: Annotated[BacktestMetrics, Field(description="本视角下的完整核心绩效指标")]
    analysis: Annotated[BacktestTradingAnalysis, Field(description="原单和成交统计、交易分布、费用及仓位分析")]
    risk: Annotated[BacktestRisk, Field(description="本视角的回撤区间、分期收益与滚动风险")]
    equity_curve: Annotated[
        tuple[BacktestEquityPoint, ...], Field(description="按交易日升序排列的净值、基准与回撤序列")
    ]
    unit_config: Annotated[
        BacktestUnitConfig | None,
        Field(description="单回测单元视角对应的锁定配置；组合汇总视角为空"),
    ] = None
    holdings: Annotated[tuple[BacktestHoldingSummary, ...], Field(description="期末剩余持仓估值与状态摘要")] = ()
    unsettled_holdings: Annotated[
        tuple[UnsettledHoldingWarning, ...],
        Field(description="期末未了结的停牌、退市或无后续历史行情持仓警示清单"),
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDailyPosition:
    """
    回测期间每个历史交易日收盘后各回测单元的每日持仓估值快照记录。
    """

    trading_date: Annotated[date, Field(description="历史交易日")]
    unit_id: Annotated[str, Field(description="所属回测单元标识")]
    unit_name: Annotated[str, Field(description="所属回测单元展示名称")]
    security: Annotated[Security, Field(description="持仓证券")]
    shares: Annotated[int, Field(ge=1, description="日终持仓总股数或份数")]
    sellable_shares: Annotated[int, Field(ge=0, description="截至当日收盘的可卖股数或份数")]
    cost_price: Annotated[Decimal, Field(description="含买入费用且经送转股摊薄后的持仓成本价（元）")]
    valuation_price: Annotated[Decimal, Field(description="当日收盘采用的有效估值价格（元）")]
    market_value: Annotated[Decimal, Field(description="当日收盘持仓市值（元）")]
    unrealized_pnl: Annotated[Decimal, Field(description="当日收盘持仓浮动盈亏（元）")]
    return_rate: Annotated[Decimal, Field(description="当日收盘持仓收益率比例（0..1 口径）")]
    weight: Annotated[Decimal, Field(description="占所属回测单元当日日终总资产的仓位比例（0..1）")]
    earliest_buy_date: Annotated[date, Field(description="最早尚有剩余份额的买入批次成交日")]
    held_days: Annotated[int, Field(ge=0, description="截至当日的持有交易日数")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestMatchImpediment:
    """
    撮合遇阻或明确拒单时的时点证据。
    """

    at: Annotated[datetime, Field(description="受阻的虚拟时刻，连续竞价分笔采用该笔的有效时刻")]
    reason: Annotated[str, Field(description="用于归类的阻因")]
    detail: Annotated[str, Field(description="本次撮合依据或明确拒单说明")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestOrderImpediments:
    """
    原单存续期间仅保留首次和末次受阻证据，后续成交或撤单均保留记录。
    """

    first: Annotated[BacktestMatchImpediment, Field(description="首次有效阻因")]
    last: Annotated[BacktestMatchImpediment, Field(description="末次有效阻因")]
    count: Annotated[int, Field(ge=1, description="累计受阻次数，同一检查点内多笔分笔分别计次")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestOrderRecord:
    """
    回测账本中的委托明细视图：合并计划归属、委托限价数量与最终成交/撤单终态。
    """

    order_id: Annotated[str, Field(description="回测委托标识")]
    plan_id: Annotated[str, Field(description="关联交易计划标识")]
    batch_id: Annotated[str, Field(description="关联交易批次标识")]
    workflow_id: Annotated[str, Field(description="来源工作流标识")]
    workflow_name: Annotated[str, Field(description="来源工作流名称")]
    run_id: Annotated[str, Field(description="来源工作流轮次标识")]
    node_id: Annotated[str, Field(description="来源主交易节点标识")]
    unit_id: Annotated[str, Field(description="所属回测单元标识")]
    unit_name: Annotated[str, Field(description="所属回测单元名称")]
    security: Annotated[Security, Field(description="委托标的证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    trading_date: Annotated[date, Field(description="委托提交所属虚拟交易日")]
    submitted_at: Annotated[datetime, Field(description="委托提交生效的虚拟时刻")]
    limit_price: Annotated[Decimal, Field(description="委托限价（元，普通股 2 位小数、场内 ETF 3 位小数）")]
    shares: Annotated[int, Field(ge=1, description="委托股数或份数")]
    estimated_fee: Annotated[Decimal, Field(ge=0, description="规划阶段预估费用（元）")]
    order: Annotated[Order, Field(description="完整原单状态（含已成数量、已成金额、实计费用与终结状态）")]
    impediments: Annotated[
        BacktestOrderImpediments | None,
        Field(description="撮合受阻记录，缺乏有效证据时为空"),
    ]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestLedgerTotals:
    """
    回测报告各分栏账本与运行轮次的记录总数摘要。
    """

    orders: Annotated[int, Field(ge=0, description="委托总笔数")] = 0
    fills: Annotated[int, Field(ge=0, description="成交总笔数")] = 0
    cancels: Annotated[int, Field(ge=0, description="撤单节点动作记录总数")] = 0
    dividends: Annotated[int, Field(ge=0, description="盘前除权派息与送转股流水总数")] = 0
    daily_positions: Annotated[int, Field(ge=0, description="每日收盘持仓快照总行数")] = 0
    runs: Annotated[int, Field(ge=0, description="触发执行轮次总数")] = 0
    trade_action_runs: Annotated[int, Field(ge=0, description="含交易计划、委托或撤单动作的轮次数")] = 0


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestReportSummary:
    """
    正式回测任务与持久化回测报告的列表摘要：包含任务状态、实时推进进度、锁定配置概览与核心绩效头条。
    """

    report_id: Annotated[str, Field(description="回测任务与报告唯一标识")]
    name: Annotated[str, Field(description="回测报告展示名称")]
    notes: Annotated[str, Field(description="回测报告备注说明")]
    origin: Annotated[
        BacktestReportOrigin, Field(description="报告来源：formal 正式异步回测，canvas_replay 画布回放转存")
    ]
    status: Annotated[
        BacktestTaskStatus,
        Field(description="任务状态：queued/running/completed/cancelled/failed/interrupted"),
    ]
    created_at: Annotated[datetime, Field(description="任务创建时刻（真实墙钟）")]
    workflows: Annotated[tuple[LockedBacktestWorkflowMeta, ...], Field(description="锁定的工作流修订摘要列表")]
    units: Annotated[tuple[BacktestUnitConfig, ...], Field(description="锁定的回测单元配置列表")]
    start_date: Annotated[date, Field(description="回测起始自然日")]
    end_date: Annotated[date, Field(description="回测结束自然日")]
    trading_days_count: Annotated[int, Field(ge=0, description="区间内实际交易日总数")]
    benchmark_security: Annotated[Security, Field(description="默认对比基准指数或场内 ETF")]
    matching: Annotated[BacktestMatchingConfig, Field(description="锁定的回测撮合配置")]
    approximations: Annotated[HistoricalApproximations, Field(description="锁定的历史近似开关")]
    retain_all_node_traces: Annotated[bool, Field(description="是否保留全量无交易轮次节点逐股明细")]
    progress: Annotated[BacktestTaskProgress, Field(description="任务推进进度摘要")]
    initial_capital: Annotated[Decimal, Field(description="组合起始总本金（元）")]
    started_at: Annotated[datetime | None, Field(description="任务开始执行时刻")] = None
    ended_at: Annotated[datetime | None, Field(description="任务终结时刻；排队或运行中为空")] = None
    status_reason: Annotated[str | None, Field(description="任务取消、失败或异常重启中断时的原因摘要")] = None
    error: Annotated[Problem | None, Field(description="任务运行失败时的结构化错误详情")] = None
    ending_equity: Annotated[Decimal | None, Field(description="完成后组合期末总资产（元）")] = None
    ending_nav: Annotated[Decimal | None, Field(description="完成后组合期末单位净值")] = None
    total_return: Annotated[Decimal | None, Field(description="完成后组合累计收益率比例")] = None
    cagr: Annotated[Decimal | None, Field(description="完成后组合 250 交易日复利年化收益率比例")] = None
    max_drawdown: Annotated[Decimal | None, Field(description="完成后组合最大回撤比例")] = None
    sharpe_ratio: Annotated[Decimal | None, Field(description="完成后组合日度夏普比率")] = None
    excess_return: Annotated[Decimal | None, Field(description="完成后组合相对默认基准的累计超额收益率比例")] = None
    planning_skip_count: Annotated[
        int,
        Field(ge=0, description="全部轮次中被规划器跳过的交易意图总条数"),
    ] = 0
    incomputable_node_count: Annotated[
        int,
        Field(ge=0, description="全部轮次中处于不可计算、读取失败、超时、失败状态或存在跳过成员的节点结果数"),
    ] = 0


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestReportDetail:
    """
    单份回测报告完整详情：包含锁定配置快照、假设与降级警示横幅、组合汇总及各回测单元双层净值基准与绩效指标。
    """

    summary: Annotated[BacktestReportSummary, Field(description="报告状态、进度与概览摘要")]
    locked_config: Annotated[LockedBacktestConfig, Field(description="启动瞬间深拷贝锁定的完整配置与公式快照")]
    benchmark_security: Annotated[Security, Field(description="本次详情计算实际使用的对比基准证券（支持查询参数切换）")]
    benchmark_available: Annotated[bool, Field(description="对比基准在回测区间内是否存在可用历史日线行情")]
    benchmark_carried_days: Annotated[tuple[date, ...], Field(description="所选基准缺少当日行情并沿用前值的交易日")]
    intraday_cutoff: Annotated[datetime | None, Field(description="末日尚未收盘时的实际估值截止时间，其他情况为空")]
    ledger_totals: Annotated[BacktestLedgerTotals, Field(description="各分栏账本与运行轮次记录总数")]
    assumptions: Annotated[
        BacktestAssumptionsSummary | None,
        Field(description="假设与数据质量披露汇总；任务尚未完成时为空"),
    ] = None
    portfolio: Annotated[
        BacktestScopePerformance | None,
        Field(description="组合汇总净值曲线、基准对比、核心绩效指标与期末持仓；任务尚未完成时为空"),
    ] = None
    units: Annotated[
        tuple[BacktestScopePerformance, ...],
        Field(description="各独立回测单元的净值曲线、基准对比、核心绩效指标与期末持仓列表"),
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestRoundSummary:
    """
    持久化回测报告中的单轮运行摘要，标明该轮是否保留全量逐股节点明细。
    """

    run_id: Annotated[str, Field(description="回测轮次稳定标识")]
    sequence: Annotated[int, Field(ge=1, description="报告内按虚拟因果顺序递增的轮次序号")]
    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    workflow_name: Annotated[str, Field(description="锁定的工作流名称")]
    revision_id: Annotated[str, Field(description="锁定的工作流修订或草稿底稿标识")]
    trading_date: Annotated[date, Field(description="所属虚拟交易日")]
    virtual_time: Annotated[datetime, Field(description="触发执行的虚拟北京时间")]
    entry_id: Annotated[str, Field(description="触发入口节点标识")]
    entry_name: Annotated[str, Field(description="触发入口展示名称")]
    trigger_kind: Annotated[ReplayTriggerKind, Field(description="触发类型")]
    status: Annotated[ReplayRunStatus, Field(description="轮次执行终态")]
    plan_count: Annotated[int, Field(ge=0, description="本轮生成的交易计划笔数")]
    submitted_order_count: Annotated[int, Field(ge=0, description="本轮自动确认提交的委托笔数")]
    skip_count: Annotated[int, Field(ge=0, description="本轮规划跳过的交易意图条数")]
    cancel_request_count: Annotated[int, Field(ge=0, description="本轮撤单节点发起的撤单条数")]
    watchlist_change_count: Annotated[int, Field(ge=0, description="本轮产生真实加入或移出的股票池变更次数")]
    has_trade_action: Annotated[bool, Field(description="本轮是否产生交易计划、委托或撤单动作")]
    trace_detail_state: Annotated[
        BacktestTraceDetailState,
        Field(description="逐股明细保留状态：available 已保留逐股节点明细，summary_only 仅保留摘要与各出口计数"),
    ]
    issue_node_count: Annotated[int, Field(ge=0, description="本轮执行失败、不可计算、受上游阻断或有成员跳过的节点数")]
    problem: Annotated[Problem | None, Field(description="轮次失败或部分受阻时的主原因")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestRunDetail:
    """
    持久化回测报告单轮完整复盘详情：返回当时锁定的只读工作流画布图、轮次公式快照、各节点计数与交易裁决依据。
    """

    report_id: Annotated[str, Field(description="所属回测报告标识")]
    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    workflow_name: Annotated[str, Field(description="锁定的工作流名称")]
    revision_id: Annotated[str, Field(description="锁定的工作流修订或草稿底稿标识")]
    source_kind: Annotated[Literal["revision", "draft"], Field(description="锁定图配置来源")]
    trace_detail_state: Annotated[
        BacktestTraceDetailState,
        Field(description="逐股明细保留状态：available 或 summary_only"),
    ]
    run: Annotated[Run, Field(description="轮次基础元数据")]
    trigger_kind: Annotated[ReplayTriggerKind, Field(description="本轮触发类型")]
    graph: Annotated[Graph, Field(description="回测启动瞬间深拷贝锁定的工作流只读画布图")]
    formula_snapshots: Annotated[tuple[FormulaSnapshot, ...], Field(description="本轮引用的锁定公式快照列表")]
    node_results: Annotated[tuple[NodeResult, ...], Field(description="按拓扑序排列的各节点执行结果与出口计数")]
    trace_detail_notice: Annotated[
        str | None,
        Field(description="未落盘无交易轮次普通逐股明细时的提示文案（仅保留摘要与交易轮次依据）"),
    ] = None
    plans: Annotated[tuple[Plan, ...], Field(description="本轮生成的交易计划")] = ()
    skips: Annotated[tuple[TracePlanningSkip, ...], Field(description="本轮未生成计划的跳过裁决明细")] = ()
    orders: Annotated[tuple[Order, ...], Field(description="由本轮计划自动确认提交的原单列表")] = ()
    fills: Annotated[tuple[BookedFill, ...], Field(description="上述原单关联的已入账成交明细")] = ()
    cancels: Annotated[tuple[ReplayCancelRecord, ...], Field(description="本轮撤单节点产生的撤单执行记录")] = ()
    watchlist_diffs: Annotated[tuple[WatchlistDiff, ...], Field(description="本轮写入股票池产生的结构化变更差异")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestDeleteResult:
    """
    删除持久化回测报告的确认回执。
    """

    report_id: Annotated[str, Field(description="已删除的回测报告标识")]
    deleted: Annotated[bool, Field(description="是否成功从独立回测存储库中移除")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestBatchDeleteResult:
    """
    批量删除持久化回测报告的确认回执。
    """

    deleted_ids: Annotated[tuple[str, ...], Field(description="成功删除的回测报告标识列表")]
    missing_ids: Annotated[tuple[str, ...], Field(description="删除时已不存在的回测报告标识列表")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestComparisonTarget:
    """
    一个参与并排对比的已完成报告视角。同一份报告可同时选择组合和多个单元。
    """

    report_id: Annotated[str, Field(min_length=1, description="回测报告标识")]
    scope_id: Annotated[str, Field(min_length=1, description="组合汇总用 portfolio，单元用报告内的 unit_id")] = (
        "portfolio"
    )

    @property
    def comparison_id(self) -> str:
        """
        返回对比列标识，组合沿用报告标识，单元追加冒号和单元标识。
        """
        return self.report_id if self.scope_id == "portfolio" else f"{self.report_id}:{self.scope_id}"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ComparedBacktestReport:
    """
    单个对比视角的来源报告、完整锁定配置、假设披露与所选视角绩效。
    """

    comparison_id: Annotated[str, Field(description="对比列标识，供曲线、绩效、配置与成交差异取值")]
    scope_id: Annotated[str, Field(description="组合汇总为 portfolio，其余为对应回测单元标识")]
    scope_name: Annotated[str, Field(description="组合汇总或回测单元展示名称")]
    summary: Annotated[BacktestReportSummary, Field(description="来源报告基础摘要")]
    locked_config: Annotated[LockedBacktestConfig, Field(description="锁定的回测配置快照")]
    assumptions: Annotated[BacktestAssumptionsSummary | None, Field(description="假设与降级披露摘要")]
    metrics: Annotated[BacktestMetrics, Field(description="统一对比基准下核算的所选视角绩效指标")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestConfigDiffRow:
    """
    多回测报告并排对比中的单项配置维度差异高亮行。
    """

    key: Annotated[str, Field(description="配置对比维度稳定键名")]
    label: Annotated[str, Field(description="配置对比维度中文名称")]
    has_diff: Annotated[bool, Field(description="参与对比的各报告在该配置维度上是否存在差异")]
    values: Annotated[dict[str, str], Field(description="按 comparison_id 映射的格式化配置展示文本")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestAlignedComparisonPoint:
    """
    各对比视角在同一交易日坐标轴上的净值、水下回撤与对比基准净值点。
    """

    trading_date: Annotated[date, Field(description="对齐后的历史交易日")]
    benchmark_nav: Annotated[Decimal | None, Field(description="以对齐区间首日归一为 1.0 的对比基准净值")]
    nav_by_report: Annotated[
        dict[str, Decimal | None],
        Field(description="按 comparison_id 映射的当日单位净值；不在该报告回测区间内时为空"),
    ]
    drawdown_by_report: Annotated[
        dict[str, Decimal | None],
        Field(description="按 comparison_id 映射的当日水下回撤比例；不在该报告回测区间内时为空"),
    ]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestMetricComparisonRow:
    """
    多回测报告核心绩效指标并排对比表行。
    """

    key: Annotated[str, Field(description="绩效指标字段键名")]
    label: Annotated[str, Field(description="绩效指标中文名称")]
    values: Annotated[dict[str, Decimal | None], Field(description="按 comparison_id 映射的指标数值")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestFillAggregate:
    """
    同一单元、证券、交易日与方向的实际成交汇总。同一原单的多次部分成交只计一单。
    """

    shares: Annotated[int, Field(gt=0, description="累计成交股数或份数")]
    amount: Annotated[Decimal, Field(description="累计成交额（元）")]
    weighted_price: Annotated[Decimal, Field(description="成交额除以成交量得到的加权均价（元）")]
    fees: Annotated[Decimal, Field(description="各笔成交实际分摊的费用合计（元）")]
    order_count: Annotated[int, Field(gt=0, description="产生成交的去重原单数")]
    fill_count: Annotated[int, Field(gt=0, description="实际成交明细笔数，包含同一原单的各次部分成交")]


type FillDifference = Literal["presence", "shares", "amount", "weighted_price", "fees", "order_count", "fill_count"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestFillComparison:
    """
    共同完整交易日内所选视角的逐日成交对照项，涵盖完全一致与存在差异的成交。证券按市场与代码识别。
    """

    trading_date: Annotated[date, Field(description="成交交易日")]
    unit_id: Annotated[
        str | None, Field(description="纯组合对比时为共同单元标识，含单元对比时按所选视角汇总，此项为空")
    ]
    security: Annotated[Security, Field(description="成交证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    values: Annotated[
        dict[str, BacktestFillAggregate | None],
        Field(description="按 comparison_id 映射的实际成交汇总，空值表示该对象在此分组中无成交"),
    ]
    differences: Annotated[
        tuple[FillDifference, ...],
        Field(description="各视角间的差异项；为空表示全部视角成交完全一致，presence 表示仅部分视角有成交"),
    ]
    split_only: Annotated[bool, Field(description="是否仅原单数或成交笔数不同，量、额、加权均价与费用均相同")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestReportQuality:
    """
    来源报告全区间的规划与精细撮合质量。无适用原单或轮次时相应比例为空。
    """

    planning_skip_runs: Annotated[int, Field(ge=0, description="有规划跳过的触发轮数")]
    planning_skip_rate: Annotated[Decimal | None, Field(description="有规划跳过的轮数除以全报告触发轮数")]
    fine_degradation_rate: Annotated[Decimal | None, Field(description="降级原单数除以全报告精细模式原单数")]
    strict_rejection_rate: Annotated[Decimal | None, Field(description="缺分笔严格拒单数除以全报告精细模式原单数")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestOutsidePeriod:
    """
    对比对象在共同完整区间之前或之后的交易日与交易笔数，含尚未收盘的末日。
    """

    trading_dates: Annotated[tuple[date, ...], Field(description="该段交易日升序列表，含无成交日")]
    order_count: Annotated[int, Field(ge=0, description="该段提交的原单数")]
    fill_count: Annotated[int, Field(ge=0, description="该段实际成交笔数，含各次部分成交")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestCommonPeriod:
    """
    按各报告都已收盘的共同交易日重算各视角绩效。期初承接前次收盘权益与持仓，报告首日采用初始本金。
    """

    benchmark_available: Annotated[bool, Field(description="共同区间基准净值是否可用")]
    aligned_series: Annotated[
        tuple[BacktestAlignedComparisonPoint, ...],
        Field(description="共同完整交易日升序序列，各视角与基准均以区间期初为 1，回撤从期初重算"),
    ]
    metric_rows: Annotated[tuple[BacktestMetricComparisonRow, ...], Field(description="共同区间各视角绩效对比行")]
    execution_by_target: Annotated[
        dict[str, ExecutionStats], Field(description="按 comparison_id 映射的共同区间原单统计")
    ]
    outside_periods: Annotated[
        dict[str, tuple[BacktestOutsidePeriod, ...]],
        Field(description="按 comparison_id 映射的所选视角区间外交易，前后分段，独立于共同区间成交差异"),
    ]
    comparable_unit_ids: Annotated[
        tuple[str, ...], Field(description="纯组合对比时所有报告均有的单元标识，含单元对比时为空")
    ]
    fill_comparisons: Annotated[
        tuple[BacktestFillComparison, ...],
        Field(description="共同区间内各视角的逐日成交对照，包含一致项与各类差异项"),
    ]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class BacktestComparisonResponse:
    """
    2 至 5 个已完成回测视角的配置、原区间绩效、共同完整区间绩效与成交差异对比结果。
    """

    benchmark_security: Annotated[Security, Field(description="统一对比采用的基准指数或场内 ETF")]
    benchmark_available: Annotated[bool, Field(description="对齐日期区间内对比基准行情是否可用")]
    reports: Annotated[tuple[ComparedBacktestReport, ...], Field(description="按请求顺序排列的参与对比视角列表")]
    config_diffs: Annotated[
        tuple[BacktestConfigDiffRow, ...],
        Field(description="工作流修订、区间、单元资金费率、撮合模式、滑点量比与近似开关差异列表"),
    ]
    aligned_dates: Annotated[tuple[date, ...], Field(description="全部参与对比报告交易日并集升序列表")]
    aligned_series: Annotated[
        tuple[BacktestAlignedComparisonPoint, ...],
        Field(description="对齐交易日坐标轴上的各报告净值、回撤与基准叠加序列"),
    ]
    metric_rows: Annotated[
        tuple[BacktestMetricComparisonRow, ...],
        Field(description="核心收益、回撤、夏普、胜率盈亏比、换手率与分项费用并排对比行"),
    ]
    execution_by_target: Annotated[
        dict[str, ExecutionStats], Field(description="按 comparison_id 映射的原区间原单统计")
    ]
    report_quality: Annotated[
        dict[str, BacktestReportQuality], Field(description="按 report_id 汇总全报告执行质量，缺少假设摘要时无该项")
    ]
    common_period: Annotated[
        BacktestCommonPeriod | None,
        Field(description="共同完整区间的各视角绩效与成交差异，缺少共同完整交易日时为空"),
    ]


__all__ = [
    "ApproximationKey",
    "BacktestAlignedComparisonPoint",
    "BacktestAssetFees",
    "BacktestAssumptionsSummary",
    "BacktestAttribution",
    "BacktestCashFlow",
    "BacktestCommonPeriod",
    "BacktestComparisonResponse",
    "BacktestComparisonTarget",
    "BacktestConfigDiffRow",
    "BacktestConfigPreview",
    "BacktestContribution",
    "BacktestDailyPosition",
    "BacktestDailySnapshot",
    "BacktestDataIssues",
    "BacktestDecision",
    "BacktestDecisionCategory",
    "BacktestDecisionKind",
    "BacktestDeleteResult",
    "BacktestDiagnosticCount",
    "BacktestDividendRecord",
    "BacktestEntryActivity",
    "BacktestEquityPoint",
    "BacktestExposure",
    "BacktestFillAggregate",
    "BacktestFillComparison",
    "BacktestFillRecord",
    "BacktestFineFallback",
    "BacktestHoldingSummary",
    "BacktestImpedimentGroup",
    "BacktestIssueGroup",
    "BacktestIssueImpact",
    "BacktestIssueSample",
    "BacktestLedgerTotals",
    "BacktestLotMatch",
    "BacktestManualEntryPreview",
    "BacktestMatchImpediment",
    "BacktestMatchingConfig",
    "BacktestMatchingMode",
    "BacktestMetricComparisonRow",
    "BacktestMetrics",
    "BacktestNodeContribution",
    "BacktestOrderGroup",
    "BacktestOrderImpediments",
    "BacktestOrderRecord",
    "BacktestOutsidePeriod",
    "BacktestPositionCycle",
    "BacktestPositionCycles",
    "BacktestReportDetail",
    "BacktestReportOrigin",
    "BacktestReportQuality",
    "BacktestReportSummary",
    "BacktestRoundSummary",
    "BacktestRunDetail",
    "BacktestScopePerformance",
    "BacktestSecurityExecution",
    "BacktestSlippageMode",
    "BacktestSubmissionPeriod",
    "BacktestTaskProgress",
    "BacktestTaskStatus",
    "BacktestTraceDetailState",
    "BacktestTradingAnalysis",
    "BacktestUnitConfig",
    "BacktestUnitOverride",
    "BacktestUnitSummary",
    "BacktestWorkflowPreview",
    "BacktestWorkflowSelection",
    "CoalescedTriggerNotice",
    "ComparedBacktestReport",
    "FillDifference",
    "FineDegradationRecord",
    "HistoricalApproximations",
    "HoldingValuationStatus",
    "LockedBacktestConfig",
    "LockedBacktestWorkflowMeta",
    "LockedBacktestWorkflowSnapshot",
    "ReplayCancelOutcome",
    "ReplayCancelRecord",
    "ReplayDayTimeline",
    "ReplayRoundSummary",
    "ReplayRunStatus",
    "ReplayTriggerKind",
    "UnsettledHoldingStatus",
    "UnsettledHoldingWarning",
]
