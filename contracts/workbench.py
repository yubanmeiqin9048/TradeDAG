"""
工作台服务、存储和接口共用的命令与视图。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from contracts.common import Problem, Security
from contracts.ledger import AccountHolding, TradingEnvironment


class Form(BaseModel):
    """
    管理调用拒绝未知字段，不让调用方把草稿或数量混入确认命令。
    """

    model_config = ConfigDict(extra="forbid")


OverviewRange = Literal["7d", "30d", "90d", "all"]
OverviewAttributionDimension = Literal["unit", "workflow", "node", "security", "board"]


class OverviewPerformanceSummary(Form):
    """
    总览交易数据分析核心绩效汇总；涵盖综合收益、今日盈亏、资金仓位结构、胜率、赔率与盈亏比、回撤、连胜连亏与费用效率。
    """

    realized_pnl: Decimal = Field(description="选定范围内已实现净收益（元，已扣买卖费用，排除资金调整）")
    unrealized_pnl: Decimal | None = Field(
        default=None, description="当前活跃持仓浮动盈亏（元）；无持仓为 0，缺行情时为空"
    )
    unrealized_pnl_pct: Decimal | None = Field(
        default=None, description="当前活跃持仓浮动盈亏百分比（%）；零成本或缺行情时为空"
    )
    total_pnl: Decimal | None = Field(default=None, description="综合总收益（已实现加当前浮盈亏，元）；缺行情时为空")
    today_realized_pnl: Decimal = Field(default=Decimal(0), description="北京时间今日平仓已实现净收益（元）")
    today_holding_pnl: Decimal | None = Field(
        default=None,
        description="当前活跃持仓今日盈亏（元，昨仓按现价减昨收计算，今买按现价减含费成本计算）；无持仓为 0，缺行情或昨收时为空",
    )
    today_pnl: Decimal | None = Field(
        default=None, description="北京时间今日盈亏合计（今日平仓已实现加当前持仓今日盈亏，元）；缺行情或昨收时为空"
    )
    today_pnl_reason: str | None = Field(default=None, description="今日盈亏不可计算时的中文原因")
    total_cash: Decimal = Field(default=Decimal(0), description="当前筛选范围内活跃交易单元现金合计（元）")
    reserved_cash: Decimal = Field(default=Decimal(0), description="当前筛选范围内在途买单预占现金合计（元）")
    total_equity: Decimal | None = Field(
        default=None, description="当前筛选范围内总资产（总现金加当前持仓市值，元）；缺行情时为空"
    )
    position_ratio_pct: Decimal | None = Field(
        default=None, description="整体仓位占比（当前持仓总市值除以总资产，%）；缺行情或零资产时为空"
    )
    occupied_holding_quota: int = Field(default=0, description="当前筛选范围内已占用持股名额合计")
    max_holding_quota: int = Field(default=0, description="当前筛选范围内持股名额上限合计")
    quota_utilization_pct: Decimal | None = Field(default=None, description="持股名额占用率（%）；无名额上限时为空")
    top3_concentration_pct: Decimal | None = Field(
        default=None, description="前三大持仓市值占当前持仓总市值比例（%）；无持仓或缺行情时为空"
    )
    mixed_environments: bool = Field(default=False, description="当前筛选范围是否同时包含实盘与模拟活跃单元")
    cumulative_return_pct: Decimal | None = Field(
        default=None, description="累计收益率（%，仅在筛选范围具备明确周期本金基准时计算）"
    )
    total_fees: Decimal = Field(description="选定范围内累计交易费用（元）")
    total_turnover: Decimal = Field(default=Decimal(0), description="选定范围内买卖总成交金额（元）")
    buy_count: int = Field(description="选定范围内历史买入笔数")
    sell_count: int = Field(description="选定范围内卖出平仓笔数")
    trade_count: int = Field(description="选定范围内交易总笔数（买入加卖出）")
    win_count: int = Field(description="盈利平仓笔数（净收益大于零）")
    loss_count: int = Field(description="亏损平仓笔数（净收益小于零）")
    flat_count: int = Field(description="持平平仓笔数（净收益等于零）")
    win_rate_pct: Decimal | None = Field(default=None, description="平仓胜率（%）；无平仓时为空")
    avg_trade_pnl: Decimal | None = Field(default=None, description="每笔平均平仓净收益（元）；无平仓时为空")
    avg_trade_return_pct: Decimal | None = Field(
        default=None, description="每笔平均平仓收益率（%）；无可计算平仓时为空"
    )
    profit_factor: Decimal | None = Field(
        default=None, description="利润因子（总盈利额除以总亏损额绝对值）；无亏损平仓时为空"
    )
    payoff_ratio: Decimal | None = Field(
        default=None, description="单笔赔率（单笔均盈除以单笔均亏绝对值）；缺少盈利或亏损样本时为空"
    )
    avg_win: Decimal | None = Field(default=None, description="单笔盈利平仓平均收益（元）；无盈利平仓时为空")
    avg_loss: Decimal | None = Field(default=None, description="单笔亏损平仓平均亏损（元，负数）；无亏损平仓时为空")
    avg_win_pct: Decimal | None = Field(default=None, description="盈利平仓平均收益率（%）；无盈利样本时为空")
    avg_loss_pct: Decimal | None = Field(default=None, description="亏损平仓平均收益率（%，负数）；无亏损样本时为空")
    expectancy_pct: Decimal | None = Field(default=None, description="单笔期望收益率（%）；无可计算平仓时为空")
    best_trade_pnl: Decimal | None = Field(default=None, description="单笔最大平仓收益（元）；无平仓时为空")
    worst_trade_pnl: Decimal | None = Field(default=None, description="单笔最小平仓收益（元）；无平仓时为空")
    max_drawdown: Decimal = Field(description="选定范围内累计已实现收益曲线最大回撤金额（元，非负）")
    max_drawdown_pct: Decimal | None = Field(
        default=None, description="累计已实现收益曲线最大回撤率（%，需具备明确周期本金基准）"
    )
    max_drawdown_days: int = Field(default=0, description="最大回撤持续交易点数（从峰值至谷底或尚未修复）")
    current_drawdown: Decimal = Field(
        default=Decimal(0), description="当前距历史峰值的回撤金额（元，0 表示创新高或无回撤）"
    )
    max_win_streak: int = Field(default=0, description="最大连续盈利平仓笔数")
    max_loss_streak: int = Field(default=0, description="最大连续亏损平仓笔数")
    current_streak: int = Field(default=0, description="当前连续盈亏状态（正数为连盈，负数为连亏，0 为无或持平）")
    avg_holding_days: Decimal | None = Field(default=None, description="已平仓平均持有自然日天数；无可用记录时为空")
    avg_holding_trading_days: Decimal | None = Field(
        default=None, description="已平仓平均持有交易日数（按 XSHG 交易日历）；无可用记录时为空"
    )
    fee_drag_pct: Decimal | None = Field(
        default=None, description="费用侵蚀率（累计费用除以毛盈利额，%）；无正向毛盈利时为空"
    )
    fee_turnover_bps: Decimal | None = Field(
        default=None, description="综合成交摩擦费率（累计费用除以总成交额的万分比 bps）；零成交额时为空"
    )
    min_commission_ratio_pct: Decimal | None = Field(
        default=None, description="触及最低佣金门槛的成交笔数占比（%）；无成交时为空"
    )
    open_holding_count: int = Field(description="当前活跃持仓只数（按单元与证券去重）")
    open_cost: Decimal = Field(description="当前活跃持仓含费总成本（元）")
    open_market_value: Decimal | None = Field(
        default=None, description="当前活跃持仓总市值（元）；无持仓为 0，缺行情时为空"
    )
    valuation_reason: str | None = Field(
        default=None, description="部分持仓缺少有效现价导致浮盈亏或总收益未知时的中文原因"
    )


class OverviewDailyPnl(Form):
    """
    按交易日聚合的已实现盈亏、累计收益曲线、回撤与成交活跃度节点。
    """

    trading_date: date = Field(description="北京时间交易日")
    realized_pnl: Decimal = Field(description="当日已实现净收益（元）")
    cumulative_pnl: Decimal = Field(description="截至当日的累计已实现净收益（元）")
    drawdown: Decimal = Field(description="截至当日距历史峰值的回撤金额（元，非负）")
    drawdown_pct: Decimal | None = Field(default=None, description="截至当日距峰回撤率（%，具备明确本金基准时计算）")
    cumulative_return_pct: Decimal | None = Field(
        default=None, description="截至当日累计已实现收益率（%，具备明确本金基准时计算）"
    )
    buy_count: int = Field(description="当日买入笔数")
    sell_count: int = Field(description="当日平仓卖出笔数")
    win_count: int = Field(default=0, description="当日盈利平仓笔数")
    loss_count: int = Field(default=0, description="当日亏损平仓笔数")
    turnover: Decimal = Field(default=Decimal(0), description="当日买卖总成交额（元）")
    fees: Decimal = Field(description="当日累计交易费用（元）")


class OverviewBucketStat(Form):
    """
    单一分桶维度（收益率区间、持有交易日、买卖时段、星期）的交易统计。
    """

    key: str = Field(description="分桶稳定标识")
    label: str = Field(description="分桶中文展示标签")
    count: int = Field(description="该分桶内平仓样本笔数")
    win_count: int = Field(description="盈利笔数")
    loss_count: int = Field(description="亏损笔数")
    win_rate_pct: Decimal | None = Field(default=None, description="胜率（%）；无样本时为空")
    total_pnl: Decimal = Field(description="该分桶累计已实现净收益（元）")
    avg_pnl: Decimal | None = Field(default=None, description="该分桶单笔平均净收益（元）")
    avg_return_pct: Decimal | None = Field(default=None, description="该分桶单笔平均收益率（%）")


class OverviewMonthlyPnl(Form):
    """
    按自然月汇总的已实现盈亏、胜率、成交额与费用。
    """

    month: str = Field(description="统计月份（YYYY-MM）")
    realized_pnl: Decimal = Field(description="当月已实现净收益（元）")
    fees: Decimal = Field(description="当月累计交易费用（元）")
    buy_count: int = Field(description="当月买入笔数")
    sell_count: int = Field(description="当月平仓卖出笔数")
    win_count: int = Field(description="当月盈利平仓笔数")
    loss_count: int = Field(description="当月亏损平仓笔数")
    win_rate_pct: Decimal | None = Field(default=None, description="当月平仓胜率（%）")
    turnover: Decimal = Field(description="当月买卖总成交额（元）")


class OverviewDistributions(Form):
    """
    总览二阶段多维行为与时间分布汇总（收益率直方图、持有期分桶、买入时段、星期与月度汇总）。
    """

    return_buckets: tuple[OverviewBucketStat, ...] = Field(description="单笔平仓收益率区间分布")
    holding_days_buckets: tuple[OverviewBucketStat, ...] = Field(description="按持有交易日数分桶表现")
    session_buckets: tuple[OverviewBucketStat, ...] = Field(description="按买入成交时段分桶表现")
    weekday_buckets: tuple[OverviewBucketStat, ...] = Field(description="按买入星期（周一至周五）表现")
    monthly_pnl: tuple[OverviewMonthlyPnl, ...] = Field(description="按月份升序排列的盈亏汇总")


class OverviewSkipReasonStat(Form):
    """
    规划阶段交易意图跳过原因统计项。
    """

    reason: str = Field(description="未生成固定计划的原因说明")
    count: int = Field(description="该原因跳过次数")
    share_pct: Decimal = Field(description="占全部跳过意图次数的百分比（%）")


class OverviewConfirmationStat(Form):
    """
    人工确认与自动确认两类计划的执行与平仓绩效对比。
    """

    mode: Literal["manual", "auto"] = Field(description="确认方式：manual 人工确认，auto 自动确认")
    plan_count: int = Field(description="生成的固定计划数")
    submitted_count: int = Field(description="提交形成原单数")
    filled_order_count: int = Field(description="有实际成交的原单数")
    closed_trade_count: int = Field(description="归属该确认方式的平仓笔数")
    win_rate_pct: Decimal | None = Field(default=None, description="平仓胜率（%）")
    realized_pnl: Decimal = Field(description="归属已实现净收益（元）")


class OverviewExecutionFunnel(Form):
    """
    信号意图到固定计划、原单提交与最终成交的执行转化漏斗及滑点质量统计。
    """

    intent_count: int = Field(description="工作流产生的交易意图总数")
    skipped_intent_count: int = Field(description="规划阶段跳过未生成计划的意图数")
    plan_count: int = Field(description="生成的固定计划总数")
    pending_plan_count: int = Field(description="当前仍待确认或等待证据的未发计划数")
    expired_plan_count: int = Field(description="超期失效计划数")
    cancelled_plan_count: int = Field(description="人工取消计划数")
    replaced_plan_count: int = Field(description="被同来源新目标替换的旧计划数")
    other_invalid_plan_count: int = Field(description="其他原因失效计划数")
    submitted_order_count: int = Field(description="已提交形成原单总数")
    filled_order_count: int = Field(description="全部成交原单数")
    partial_cancelled_order_count: int = Field(description="部分成交且余量已撤原单数")
    rejected_order_count: int = Field(description="废单、拒单或确认未发原单数")
    open_order_count: int = Field(description="仍在途或尚未核清原单数")
    fill_rate_pct: Decimal | None = Field(default=None, description="已提交原单总股数成交率（%）")
    avg_slippage_bps: Decimal | None = Field(
        default=None, description="平均成交滑点（bps，正数表示不利滑点，负数表示优于限价改善）"
    )
    buy_slippage_bps: Decimal | None = Field(default=None, description="买入平均成交滑点（bps）")
    sell_slippage_bps: Decimal | None = Field(default=None, description="卖出平均成交滑点（bps）")
    slippage_sample_count: int = Field(description="参与滑点统计的有成交原单数")
    top_skip_reasons: tuple[OverviewSkipReasonStat, ...] = Field(description="规划跳过原因 Top 排行")
    confirmation_stats: tuple[OverviewConfirmationStat, ...] = Field(description="人工确认与自动确认执行对比")


class OverviewOpenPosition(Form):
    """
    按交易单元与证券合并的当前活跃持仓实时估值与今日盈亏明细。
    """

    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="持仓证券")
    board: str = Field(description="所属市场板块中文名")
    shares: int = Field(description="当前总持仓股数")
    sellable_shares: int = Field(description="当前可卖股数（扣除 T+1 当日买入与在途卖单预占）")
    cost_price: Decimal = Field(description="含费加权持仓成本价（元/股，三位小数）")
    cost: Decimal = Field(description="含费总持仓成本（元）")
    last_price: Decimal | None = Field(default=None, description="最新行情价（元）；缺行情时为空")
    previous_close: Decimal | None = Field(default=None, description="有效昨收参考价（元）；缺行情时为空")
    change_pct: Decimal | None = Field(default=None, description="当日涨跌幅（%）；缺行情时为空")
    market_value: Decimal | None = Field(default=None, description="当前持仓市值（元）；缺行情时为空")
    position_weight_pct: Decimal | None = Field(
        default=None, description="占当前筛选范围总持仓市值比例（%）；缺行情时为空"
    )
    today_pnl: Decimal | None = Field(default=None, description="该持仓今日盈亏（元）；缺现价或昨收时为空")
    unrealized_pnl: Decimal | None = Field(default=None, description="该持仓累计浮动盈亏（元）；缺行情时为空")
    unrealized_pnl_pct: Decimal | None = Field(default=None, description="该持仓累计浮动收益率（%）；缺行情时为空")
    earliest_bought_date: date = Field(description="尚有剩余份额的最早买入交易日")
    holding_days: int = Field(description="自然日持有天数")
    holding_trading_days: int | None = Field(default=None, description="交易日持有天数（按 XSHG 日历）")
    lot_count: int = Field(description="合并包含的活动持仓批次数")
    workflow_id: str | None = Field(default=None, description="最近买入来源工作流身份；外部分配持仓为空")
    workflow_name: str | None = Field(default=None, description="最近买入来源工作流名称")
    valuation_reason: str | None = Field(default=None, description="缺行情导致估值未知时的中文原因")


class OverviewClosedTrade(Form):
    """
    单笔卖出平仓收益明细；按 FIFO 成本精确核算净收益、收益率、持有交易日与来源工作流节点。
    """

    fill_id: str = Field(description="本地成交稳定身份")
    order_id: str = Field(description="所属本地原单身份")
    plan_id: str = Field(description="关联固定计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="成交证券")
    board: str = Field(default="", description="所属市场板块中文名")
    trading_date: date = Field(description="卖出成交交易日（北京时间）")
    buy_date: date | None = Field(default=None, description="对应 FIFO 买入交易日；源自外部调拨仓位时为空")
    holding_days: int | None = Field(default=None, description="持有自然日天数；无买入日时为空")
    holding_trading_days: int | None = Field(default=None, description="持有交易日数（按 XSHG 日历）；不可计算时为空")
    buy_workflow_id: str | None = Field(default=None, description="对应最早 FIFO 买入批次的来源工作流身份")
    buy_workflow_name: str | None = Field(default=None, description="对应买入来源工作流名称")
    sell_workflow_id: str | None = Field(default=None, description="触发卖出的工作流身份")
    sell_workflow_name: str | None = Field(default=None, description="触发卖出的工作流名称")
    sell_node_id: str | None = Field(default=None, description="触发卖出的主交易节点标识")
    sell_node_name: str | None = Field(default=None, description="触发卖出的主交易节点名称")
    shares: int = Field(description="卖出股数")
    cost: Decimal = Field(description="已售份额含费买入成本（元）")
    proceeds: Decimal = Field(description="扣除卖出费用后的卖出净额（元）")
    fee: Decimal = Field(description="本次卖出交易费用（元）")
    realized_pnl: Decimal = Field(description="本笔平仓净收益（元）")
    return_pct: Decimal | None = Field(default=None, description="本笔平仓收益率（%）；零成本时为空")


class OverviewBuyPerformance(Form):
    """
    历史买入批次的完整归因收益视图；追踪每笔买入的已卖出落袋收益、剩余持仓浮盈亏、总收益、持有交易日与来源工作流。
    """

    fill_id: str = Field(description="买入成交稳定身份")
    order_id: str = Field(description="买入原单身份")
    plan_id: str = Field(description="买入计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="买入证券")
    board: str = Field(default="", description="所属市场板块中文名")
    workflow_id: str | None = Field(default=None, description="来源工作流身份")
    workflow_name: str | None = Field(default=None, description="来源工作流名称")
    main_node_id: str | None = Field(default=None, description="来源买入节点标识")
    main_node_name: str | None = Field(default=None, description="来源买入节点名称")
    bought_date: date = Field(description="买入成交交易日（北京时间）")
    bought_shares: int = Field(description="原始买入股数")
    avg_buy_price: Decimal = Field(description="含费买入均价（元/股，三位小数）")
    bought_cost: Decimal = Field(description="原始含费买入总成本（元）")
    status: Literal["open", "partial", "closed"] = Field(description="该笔买入当前状态：持仓中、部分卖出或已清仓")
    sold_shares: int = Field(description="截至目前已卖出股数")
    remaining_shares: int = Field(description="当前仍持有股数")
    last_price: Decimal | None = Field(default=None, description="当前现价（元）；已清仓或缺行情时为空")
    holding_days: int = Field(description="持有自然日天数（已清仓计至最后卖出日，未清仓计至今日）")
    holding_trading_days: int | None = Field(default=None, description="持有交易日数（按 XSHG 日历）")
    realized_pnl: Decimal = Field(description="已卖出部分落袋净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="剩余持仓浮动盈亏（元）；已清仓为 0，缺行情时为空")
    total_pnl: Decimal | None = Field(default=None, description="该笔买入总收益（已实现加浮盈亏，元）；缺行情时为空")
    return_pct: Decimal | None = Field(default=None, description="该笔买入综合收益率（%）；缺行情或零成本时为空")
    valuation_reason: str | None = Field(default=None, description="剩余持仓缺现价时的中文原因")


class OverviewAttributionRow(Form):
    """
    统一的多维收益归因行（支持按交易单元、工作流、交易节点、证券标的、市场板块聚合）。
    """

    dimension: OverviewAttributionDimension = Field(description="归因维度")
    key: str = Field(description="归因项稳定唯一键")
    label: str = Field(description="归因项主展示名称")
    sublabel: str | None = Field(default=None, description="归因项辅助说明（如所属工作流、板块涨跌幅或代码）")
    unit_id: str | None = Field(default=None, description="关联交易单元身份（unit 维度）")
    workflow_id: str | None = Field(default=None, description="关联工作流身份（workflow/node 维度）")
    node_id: str | None = Field(default=None, description="关联节点标识（node 维度）")
    environment: TradingEnvironment | None = Field(default=None, description="交易环境（unit 维度）")
    security: Security | None = Field(default=None, description="关联证券标的（security 维度）")
    buy_count: int = Field(description="选定范围内买入笔数")
    sell_count: int = Field(description="选定范围内平仓卖出笔数")
    win_count: int = Field(description="盈利平仓笔数")
    loss_count: int = Field(description="亏损平仓笔数")
    win_rate_pct: Decimal | None = Field(default=None, description="平仓胜率（%）；无平仓时为空")
    profit_factor: Decimal | None = Field(default=None, description="利润因子；无亏损样本时为空")
    avg_return_pct: Decimal | None = Field(default=None, description="平仓平均收益率（%）")
    realized_pnl: Decimal = Field(description="已实现净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="当前持仓浮动盈亏（元）；缺行情或不适用时为空")
    total_pnl: Decimal | None = Field(default=None, description="综合收益（元）；缺行情时为空")
    total_fees: Decimal = Field(description="累计交易费用（元）")
    turnover: Decimal = Field(description="累计成交金额（元）")
    open_positions: int = Field(description="当前活跃持仓只数")
    valuation_reason: str | None = Field(default=None, description="因缺行情导致浮盈亏未知时的中文原因")


class OverviewFilterOption(Form):
    """
    总览下钻筛选下拉项（活跃交易单元或工作流）。
    """

    id: str = Field(description="筛选对象稳定身份")
    name: str = Field(description="展示名称")
    environment: TradingEnvironment | None = Field(default=None, description="交易单元所属环境；工作流为空")


class OverviewFilterOptions(Form):
    """
    总览当前可选的下钻筛选目录。
    """

    units: tuple[OverviewFilterOption, ...] = Field(description="当前环境范围内活跃交易单元列表")
    workflows: tuple[OverviewFilterOption, ...] = Field(description="可选工作流列表")


class OverviewDetailTotals(Form):
    """
    总览各分页明细视图在当前筛选条件下的完整记录总数，供前端标签角标展示而不加载全量行。
    """

    open_positions: int = Field(description="当前合并活跃持仓总数")
    buy_records: int = Field(description="选定范围内历史买入记录总数")
    closed_trades: int = Field(description="选定范围内平仓交易记录总数")
    units: int = Field(description="交易单元归因条目总数")
    workflows: int = Field(description="工作流归因条目总数")
    nodes: int = Field(description="交易节点归因条目总数")
    securities: int = Field(description="证券标的归因条目总数")
    boards: int = Field(description="市场板块归因条目总数")


class Preset(Form):
    """
    命名预设；应用时复制参数至节点。
    """

    preset_id: str = Field(description="稳定预设身份")
    formula_id: str = Field(description="当前公式身份")
    name: str = Field(description="预设名称")
    parameters: dict[str, float] = Field(description="实际参数值，不引用节点")


class AllocateLot(Form):
    """
    已有持仓归属须提供可核对的原始批次依据。
    """

    security: Security = Field(description="证券身份")
    shares: int = Field(gt=0, description="分配股数")
    bought: date = Field(description="买入成交日")
    amount: Decimal = Field(description="买入金额，元")
    fee: Decimal = Field(description="已确定的批次买入费用，元")


class Allocation(Form):
    """
    从最新可归属资产分配至指定单元；不使用快照覆盖单元余额。
    """

    unit_id: str = Field(description="目标单元")
    account_snapshot_id: str = Field(description="用于预览的账户证据")
    cash: Decimal = Field(ge=0, description="拟分配现金，元")
    lots: tuple[AllocateLot, ...] = Field(description="拟归属的已有持仓批次")


class AllocationView(Form):
    """
    预览身份只允许确认一次；确认须重验账户事实和预占。
    """

    allocation_id: str = Field(description="归属预览和确认的稳定身份")
    allocation: Allocation = Field(description="固定预览内容")
    snapshot_received_at: datetime = Field(description="预览使用的已保存账户快照时间")
    status: Literal["preview", "confirmed"] = Field(description="预览或已确认")


class Unassigned(Form):
    """
    尚未归属的资产及外部账户差异。
    """

    account_snapshot_id: str = Field(description="账户证据身份")
    snapshot_received_at: datetime = Field(description="所用已保存账户快照的采集时间")
    cash: Decimal | None = Field(description="未分配现金，元；现金证据不可用时为空")
    holdings: tuple[AccountHolding, ...] = Field(description="未分配持仓，股")
    differences: tuple[str, ...] = Field(description="待核对差异，受影响交易不得继续")


class TerminalCheckView(Form):
    """
    终端连接过程中的单项检查结果，分别表达人工登录、账户身份核验与完整账户核对状态。
    """

    state: Literal["verified", "failed", "unverified", "pending"] = Field(
        description="检查状态：已通过、失败、未核验或待执行"
    )
    reason: str | None = Field(default=None, description="脱敏后的检查说明；通过时为空")


class TerminalSessionStatus(Form):
    """
    终端会话的连接、人工登录、绑定账户核验与完整账户核对状态，供插件页与状态接口统一展示恢复路径。
    """

    connection_state: Literal["unselected", "unavailable", "offline", "reconnecting", "connected", "blocked"] = Field(
        description="终端连接状态：未选用、插件不可用、离线等待用户连接、自动重连中、已连接或身份/核对受阻"
    )
    login: TerminalCheckView = Field(description="终端运行与人工登录检查结果")
    identity: TerminalCheckView = Field(description="绑定账户与交易日的身份核验结果")
    reconciliation: TerminalCheckView = Field(description="完整账户核对（活动、资金、持仓、冻结）结果")
    orders_blocked: bool = Field(description="当前是否阻止提交新委托；完整核对通过前固定为 true")
    checked_at: datetime | None = Field(default=None, description="最近一次当前会话核对时间；尚未核对为空")
    recovery_action: (
        Literal["select_plugin", "configure_plugin", "check_login", "verify_account", "connect", "reconcile"] | None
    ) = Field(default=None, description="建议用户执行的下一步恢复操作；已连接且核对通过时为空")
    recovery_hint: str | None = Field(default=None, description="面向用户的下一步操作提示；正常时为空")


class ServiceStatus(Form):
    """
    分别显示各项能力和内置服务的最新证据。插件启动状态和外部读取状态分开显示。
    """

    service: Literal["sources", "market", "terminal", "calendar", "scheduler", "reconciliation"] = Field(
        description="能力或内置服务身份"
    )
    state: Literal["available", "limited", "failed", "unknown", "idle", "open", "closed"] = Field(
        description="外部可用性、空闲状态或日历判定"
    )
    checked_at: datetime | None = Field(description="最近检查时间；未检查为空")
    reason: str | None = Field(description="脱敏后的状态说明")
    plugin_state: Literal["unselected", "unavailable", "partial", "available"] | None = Field(
        default=None,
        description="能力对应的插件加载与启动汇总状态；内置服务或尚未插件化的能力为空",
    )
    terminal_session: TerminalSessionStatus | None = Field(
        default=None,
        description="终端接入能力的登录、身份核验与完整核对细分状态；非终端能力或内置服务为空",
    )


class PluginCapabilityView(Form):
    """
    单个插件某项声明或被选能力的兼容与启用状态。
    """

    capability_id: str = Field(description="能力类型标识")
    declared_version: int | None = Field(description="插件声明的能力接口主版本；加载失败或未声明时为空")
    state: Literal["discovered", "incompatible", "unselected", "unavailable", "available"] = Field(
        description="该插件此项能力的兼容与启用状态"
    )
    selected: bool = Field(description="本次启动时是否被该能力选中")
    reason: str | None = Field(description="脱敏后的不可用或不兼容说明")


class PluginView(Form):
    """
    通用插件目录中的单个已安装 Python 插件包快照；状态仅反映加载与启动结果，不代表外部服务可达。
    """

    plugin_id: str = Field(description="pyproject.toml [tool.tradedag] 声明的插件唯一标识")
    package_name: str | None = Field(default=None, description="Python 发行版包名（[project].name）")
    name: str = Field(description="插件展示名称")
    version: str | None = Field(description="pyproject.toml 声明的版本号；无法加载或未发现时为空")
    framework_version: int | None = Field(description="插件声明的通用框架主版本；无法加载或未发现时为空")
    requires_python: str | None = Field(
        default=None,
        description="pyproject.toml 声明的 Python 版本要求；无法解析或未发现时为空",
    )
    state: Literal[
        "discovered",
        "incompatible",
        "unselected",
        "load_failed",
        "pending_config",
        "invalid_config",
        "start_failed",
        "available",
        "close_failed",
        "not_found",
    ] = Field(description="插件加载与启动生命周期状态")
    reason: str | None = Field(description="脱敏后的状态或失败说明")
    dependencies: tuple[str, ...] = Field(description="插件声明的第三方依赖列表")
    configurable: bool = Field(description="当前插件是否允许查看与保存配置")
    capabilities: tuple[PluginCapabilityView, ...] = Field(description="插件声明或被选中的各项能力状态")
    source_kind: Literal["git", "zip", "local", "editable", "package", "memory"] = Field(
        default="package",
        description="插件包安装来源类型；editable 表示可编辑本地源码链接（pip install -e）",
    )
    source_location: str | None = Field(
        default=None,
        description="Git 脱敏仓库地址，或开启开发者模式/本地源码时展示的路径",
    )
    source_ref: str | None = Field(default=None, description="Git 分支或标签引用")
    installed_commit: str | None = Field(default=None, description="Git 安装时的完整提交 SHA")
    repository_url: str | None = Field(
        default=None,
        description="自动绑定的上游 Git 仓库地址（来自 Git 安装源或 pyproject.toml [project.urls].Repository）",
    )
    editable: bool = Field(default=False, description="是否为可编辑本地源码链接（卸载仅解除链接，不删原目录）")
    previous_version: str | None = Field(default=None, description="可回退的上一可用版本号")
    can_rollback: bool = Field(default=False, description="是否存在可手动回退的上一可用版本快照")
    latest_version: str | None = Field(default=None, description="自动检查到的更高可用版本号")
    latest_tag: str | None = Field(default=None, description="自动检查到的最新可用标签名")
    update_checked_at: datetime | None = Field(default=None, description="最近一次检查上游更新的时间")
    can_reload: bool = Field(default=False, description="当前开发者模式下是否允许手动重载源码及资源")
    reload_epoch: int = Field(default=0, description="当前运行代次的手动重载计数")
    is_managed: bool = Field(default=False, description="是否由工作台托管安装（非可编辑本地源码且非内存替身）")


class CapabilitySummaryView(Form):
    """
    宿主已注册能力的汇总状态与选择；区分插件自身启动状态与外部读取观测状态。
    """

    capability_id: str = Field(description="宿主注册的能力类型标识")
    name: str = Field(description="能力类型中文名")
    api_version: int = Field(description="宿主当前要求的能力接口主版本")
    selection: Literal["single", "multiple"] = Field(description="能力选择策略：单选或多选")
    active_selection: tuple[str, ...] = Field(description="当前生效的插件标识列表；单选未选时为空列表")
    configured_selection: tuple[str, ...] = Field(description="已持久化的插件标识列表；保存后立即切换生效")
    plugin_state: Literal["unselected", "unavailable", "partial", "available"] = Field(
        description="所选插件的加载与启动汇总状态"
    )
    service_state: Literal["available", "limited", "failed", "unknown"] = Field(
        description="结合插件状态与最近外部观测的综合可用状态"
    )
    checked_at: datetime | None = Field(description="最近外部读取或核验时刻；尚无观测时为空")
    reason: str | None = Field(description="脱敏后的能力可用性说明")
    terminal_session: TerminalSessionStatus | None = Field(
        default=None,
        description="终端接入能力的登录、身份核验与完整核对细分状态；非终端能力为空",
    )


class PendingPluginUpgradeView(Form):
    """
    因需要替换已加载的共享依赖而等待用户发起重启的插件安装或升级记录。
    """

    plugin_id: str = Field(description="目标插件标识")
    operation: Literal["install", "upgrade"] = Field(description="操作类型：首次安装或升级")
    version: str = Field(description="待应用的语义化版本号")
    source_kind: Literal["zip", "git"] = Field(description="安装包来源类型")
    packages: tuple[str, ...] = Field(description="需在重启期间更新的已加载共享依赖规范")
    created_at: datetime = Field(description="进入待重启队列的时间")


class PluginUpgradeNoticeView(Form):
    """
    重启更新依赖或启动核验失败时保留的脱敏恢复通知。
    """

    plugin_id: str = Field(description="相关插件标识")
    version: str | None = Field(default=None, description="相关目标版本号")
    message: str = Field(description="脱敏后的中文恢复说明")
    created_at: datetime = Field(description="通知记录时间")


class PluginsOverview(Form):
    """
    通用插件管理页的完整快照，包含全部插件、能力汇总、开发者模式与待重启升级列表。
    """

    plugins: tuple[PluginView, ...] = Field(description="已发现或已选用的全部插件状态列表")
    capabilities: tuple[CapabilitySummaryView, ...] = Field(description="宿主已注册能力的汇总状态与选择")
    directory_error: str | None = Field(default=None, description="读取插件目录失败时的脱敏提示；正常时为空")
    developer_mode: bool = Field(default=False, description="工作台级开发者模式开关状态")
    pending_upgrades: tuple[PendingPluginUpgradeView, ...] = Field(
        default=(),
        description="因替换已加载依赖而等待用户发起重启的升级列表",
    )
    upgrade_notices: tuple[PluginUpgradeNoticeView, ...] = Field(
        default=(),
        description="重启后依赖更新或自动回退产生的脱敏通知",
    )


class PluginConfigFieldView(Form):
    """
    插件声明的单个配置字段元数据；宿主据此渲染表单控件与必填提示。
    """

    key: str = Field(description="配置字段键名")
    label: str = Field(description="配置字段显示名称")
    kind: Literal["text", "path", "integer", "boolean", "choice", "secret"] = Field(description="配置控件类型")
    description: str = Field(description="配置字段填写说明")
    required: bool = Field(description="是否必填")
    choices: tuple[str, ...] = Field(description="可选项列表，仅用于 choice 类型")
    default: str | int | bool | None = Field(default=None, description="未填写时的默认值；secret 字段固定为空")


class PluginConfigView(Form):
    """
    同一插件的各项能力共用这份配置。敏感字段只显示是否已设置，不返回密文。
    """

    plugin_id: str = Field(description="插件唯一标识")
    name: str = Field(description="插件展示名称")
    fields: tuple[PluginConfigFieldView, ...] = Field(description="插件声明的全部配置字段元数据")
    values: dict[str, StrictStr | StrictInt | StrictBool] = Field(
        description="已保存的非敏感字段当前值，已补全声明的默认值；不含 secret 字段"
    )
    secrets: dict[str, bool] = Field(description="各 secret 字段是否已设置，不含密文")


class SingleCapabilitySelection(Form):
    """
    单选能力的插件选择提交体；传空值表示取消选用。
    """

    plugin_id: StrictStr | None = Field(description="选用的单个插件标识；空值表示不选用")


class MultipleCapabilitySelection(Form):
    """
    多选能力的插件选择提交体；传空列表表示不选用任何插件。
    """

    plugin_ids: list[StrictStr] = Field(description="选用的插件标识列表，按顺序去重保存")


class LocalPluginInstallRequest(Form):
    """
    开发者模式下预览或以可编辑方式链接本机插件源码目录的请求体。
    """

    directory: StrictStr = Field(min_length=1, description="本机插件源码目录路径")


class PluginInstallRequest(Form):
    """
    统一插件安装或升级请求体，支持 ZIP（Base64）与 Git 分支或标签两种来源。
    """

    source_kind: Literal["zip", "git"] = Field(description="安装包来源类型")
    filename: StrictStr | None = Field(default=None, description="source_kind 为 zip 时的原始文件名")
    content_base64: StrictStr | None = Field(default=None, description="source_kind 为 zip 时的 Base64 编码压缩包内容")
    repo_url: StrictStr | None = Field(default=None, description="source_kind 为 git 时的仓库地址")
    ref: StrictStr | None = Field(default=None, description="source_kind 为 git 时的分支或标签名称")


class DeveloperModeRequest(Form):
    """
    工作台级开发者模式开关请求体。
    """

    enabled: StrictBool = Field(description="是否开启开发者模式")


class PluginOperationResult(Form):
    """
    统一插件安装、升级或回退操作的结果视图。
    """

    status: Literal["installed", "upgraded", "rolled_back", "restart_required"] = Field(
        description="最终操作状态：已安装、已升级、已回退或待用户重启完成依赖替换"
    )
    plugin: PluginView | None = Field(default=None, description="已生效或已登记的插件视图；待重启时为空")
    pending_upgrade: PendingPluginUpgradeView | None = Field(
        default=None, description="待重启升级记录；仅 status 为 restart_required 时非空"
    )
    installed_dependencies: tuple[str, ...] = Field(default=(), description="本次自动补齐或更新的依赖规范")
    message: str = Field(description="面向用户的脱敏中文操作结果说明")


class PluginUninstallResult(Form):
    """
    插件卸载操作结果，明确是否删除配置以及停用的能力列表。
    """

    plugin_id: str = Field(description="已卸载的插件标识")
    config_deleted: bool = Field(description="是否已删除当前数据目录中的插件配置与凭据")
    files_deleted: bool = Field(description="是否删除了工作台托管的安装目录文件")
    deactivated_capabilities: tuple[str, ...] = Field(description="本次停用的能力标识列表")
    message: str = Field(description="脱敏后的中文卸载结果说明")


class RestartRequestResult(Form):
    """
    用户发起重启并完成待处理依赖升级的响应结果。
    """

    scheduled: bool = Field(description="是否已调度工作台退出并重启")
    pending_count: int = Field(description="待重启应用的升级项数量")
    message: str = Field(description="面向用户的中文重启提示")


class PluginInstallCapabilityView(Form):
    """
    安装前预览中单项声明能力的兼容性判断结果。
    """

    capability_id: str = Field(description="能力类型标识")
    declared_version: int = Field(description="插件声明的能力接口主版本")
    state: Literal["discovered", "incompatible"] = Field(description="与当前宿主的兼容性状态")
    reason: str | None = Field(description="脱敏后的不兼容说明")


class PluginInstallPreview(Form):
    """
    插件安装或升级前的静态清单、兼容性与依赖核验结果；不修改虚拟环境也不调用 start()。
    """

    plugin_id: str = Field(description="pyproject.toml 声明的插件唯一标识")
    package_name: str = Field(default="", description="Python 发行版包名（[project].name）")
    name: str = Field(description="插件展示名称")
    version: str = Field(description="pyproject.toml 声明的版本号")
    framework_version: int = Field(description="插件声明的框架主版本")
    requires_python: str = Field(description="pyproject.toml 声明的 Python 版本要求")
    capabilities: tuple[PluginInstallCapabilityView, ...] = Field(description="声明的能力及兼容性列表")
    dependencies: tuple[str, ...] = Field(description="声明的 PEP 508 依赖列表")
    compatible: bool = Field(description="框架、Python 与全部声明能力是否均兼容当前宿主")
    already_installed: bool = Field(description="当前环境是否已安装同 plugin_id 的插件包")
    installed_version: str | None = Field(description="已安装版本号；未安装或未知时为空")
    can_install: bool = Field(description="是否允许执行本次安装或升级（不含需重启冲突阻断）")
    reason: str | None = Field(description="脱敏后的不兼容、依赖冲突、需重启或重复安装升级指引")
    source_kind: Literal["zip", "git", "editable"] = Field(default="zip", description="安装包来源类型")
    dependency_conflicts: tuple[str, ...] = Field(default=(), description="联合依赖检查发现的冲突说明列表")
    dependencies_to_install: tuple[str, ...] = Field(default=(), description="安装时将自动补齐或升级的依赖")
    restart_packages: tuple[str, ...] = Field(default=(), description="因已加载而需用户重启后替换的依赖")


class Backup(Form):
    """
    新格式备份引用，不直接向管理 API 提供任意源文件的文本。
    """

    backup_id: str = Field(description="已创建备份的身份")
    store_id: str = Field(description="原配对库身份")
    format: Literal["trading.workbench.backup/1"] = Field(description="备份格式标识")


class BackupEntry(Form):
    """
    备份列表的清单视图；成功读取清单不代表内容已校验，损坏条目仍保留目录身份。
    """

    backup_id: str = Field(description="备份目录身份")
    store_id: str | None = Field(description="清单中的原配对库身份；清单异常时为空")
    format: Literal["trading.workbench.backup/1"] | None = Field(description="清单格式；清单异常时为空")
    problem: Problem | None = Field(description="本条清单读取错误；为空也不表示已校验内容")


class RestoreTarget(Form):
    """
    恢复仅允许独立的新目录，不覆盖旧现场。
    """

    directory: str = Field(description="隔离恢复的目标空目录")


class Restored(RestoreTarget):
    """
    已验证并恢复的隔离副本，不表示已切换运行现场。
    """

    backup_id: str = Field(description="源备份身份")
    store_id: str = Field(description="已恢复库身份")


class MarketHistoryCacheStatus(Form):
    """
    独立本地历史行情缓存库的占用与覆盖范围统计。
    """

    size_bytes: int = Field(ge=0, description="本地历史行情缓存库及其 WAL 伴随文件占用的总字节数")
    security_count: int = Field(ge=0, description="已缓存独立证券数量")
    day_count: int = Field(ge=0, description="已缓存独立历史交易日数量")
    min_trading_date: date | None = Field(default=None, description="已缓存的最早历史交易日；缓存为空时为空")
    max_trading_date: date | None = Field(default=None, description="已缓存的最晚历史交易日；缓存为空时为空")
