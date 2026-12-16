"""
工作台 HTTP 专用请求与响应模型。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr

from contracts.common import Security, Side, Subject
from contracts.data import Stamp
from contracts.execution import Order, Plan
from contracts.formulas import Definition, FormulaUse
from contracts.ledger import TradingEnvironment, Unit
from contracts.workbench import Form
from contracts.workflows import Graph, GraphWarning, PortDescriptor, Run, Workflow


class SaveGraph(Form):
    """
    预期修订与整份草稿；保存时在同一事务校验修订身份。
    """

    expected_revision_id: str = Field(description="客户端编辑时依据的修订身份")
    graph: Graph = Field(description="准备校验或保存的完整工作流草稿")


class Name(Form):
    """
    创建、复制或重命名资源所用的展示名称。
    """

    name: str = Field(min_length=1, description="展示名称")


class Permission(Form):
    """
    按交易环境显式切换实盘或模拟提交授权。
    """

    environment: TradingEnvironment = Field(description="目标交易环境：实盘或模拟")
    authorized: bool = Field(description="是否允许该环境从新轮次提交")


class Trigger(Form):
    """
    手动运行明确显示的保存修订；修订已变更则拒绝。
    """

    revision_id: str = Field(description="界面展示的已保存修订，不接受草稿")


class NodeType(Form):
    """
    节点目录；声明节点类型及默认端口契约，具体字段和取值见 Graph 中同 kind 的配置模式。
    """

    kind: str = Field(description="节点类型，对应 Node.config.kind")
    name: str = Field(description="节点类型中文名")
    input_types: tuple[str, ...] = Field(description="允许的集合类型")
    ports: tuple[PortDescriptor, ...] = Field(description="节点默认声明的输入与输出端口契约")


class Validation(Form):
    """
    校验通过的结果；不通过返回带定位的 Problem。
    """

    valid: Literal[True] = Field(description="整份输入合法，尚未保存或提交")
    warnings: tuple[GraphWarning, ...] = Field(
        default=(),
        description="非阻断的规则诊断警告（重复规则、简单区间矛盾、同参数同因子确定遮蔽）；不阻止保存",
    )


class Trial(Form):
    """
    当前编辑定义的单对象试算，不产生轮次或计划。
    """

    definition: Definition = Field(description="整份待试算的公式文本、参数和输出定义")
    use: FormulaUse = Field(description="选定输出、参数、周期及窗口")
    subject: Subject = Field(description="一只证券或指定单元的一份持仓")


class TrialValue(Form):
    """
    试算使用的实际口径和采集依据。
    """

    outputs: dict[str, float] = Field(description="选定输出名到双精度计算值；信号只能为零或一")
    use: FormulaUse = Field(description="本次实际输入规范及参数")
    inputs: tuple[Stamp, ...] = Field(description="已固定输入的采集依据")
    matched: bool | None = Field(default=None, description="仅筛选公式是否通过；命名输出试算不适用")


class CopyUnit(Name):
    """
    创建时明确交易环境，只有虚拟单元可指定初始资金。
    """

    environment: TradingEnvironment = Field(description="实盘或模拟，创建后固定")
    initial_cash: Decimal | None = Field(default=None, ge=0, decimal_places=2, description="虚拟初始资金，默认一百万元")


class CreateUnit(CopyUnit):
    """
    新建单元时指定持股和分配规则。
    """

    max_holdings: int = Field(ge=1, description="最大持股数")
    allocation: Literal["equal_batch", "remaining_holding_quota"] = Field(description="资金分配规则")


class CurrentCycle(Form):
    """
    绑定用户正在操作的模拟周期，防止过期页面修改新周期。
    """

    cycle_id: str = Field(min_length=1, description="当前模拟周期身份")


class ResetSimulation(CurrentCycle):
    """
    以指定的初始资金重开空仓模拟周期。
    """

    initial_cash: Decimal = Field(ge=0, decimal_places=2, description="新周期初始金额（元）")


class AdjustCash(CurrentCycle):
    """
    模拟资金增减指令。
    """

    amount: Decimal = Field(decimal_places=2, description="资金变动（元），正数追加，负数减少")


class ReturnCash(Form):
    """
    将交易单元内未预占现金转回未分配现金，不依赖完整现金核对通过。
    """

    amount: Decimal = Field(gt=0, description="拟转回未分配的现金金额，单位元，须精确到分")


class PluginConfigUpdate(Form):
    """
    更新单个插件的共享配置；未包含或留空的 secret 字段保留原已保存值。
    """

    values: dict[str, StrictStr | StrictInt | StrictBool] = Field(
        description="按插件声明字段提交的配置键值；secret 字段留空或省略时保留原值"
    )


class TerminalRuntimeView(Form):
    """
    终端运行区所需的精简会话状态；终端插件选择与配置统一由通用插件接口管理。
    """

    plugin_id: str | None = Field(description="本次启动生效的终端插件标识；未选用时为空")
    plugin_name: str | None = Field(description="本次启动生效的终端插件展示名称；未选用或未发现时为空")
    plugin_version: str | None = Field(description="本次启动生效的终端插件版本号；未加载时为空")
    session_ready: bool = Field(description="本次启动是否已建立可用终端会话，可发起连接或重连")
    state: Literal["available", "limited", "failed", "unknown"] = Field(description="最近连接核验结果")
    reason: str | None = Field(description="受限原因或操作说明")
    checked_at: datetime | None = Field(description="最近账户核验时间")
    restart_required: bool = Field(description="已保存的终端插件选择或配置与本次启动配置是否不同")


class PendingCounts(Form):
    """
    待处理视图在当前筛选条件下的完整范围统计计数，不受单次快照列表条数上限截断。
    """

    pending_plans: int = Field(description="当前筛选范围内全部待确认固定计划总数")
    authorized_plans: int = Field(description="当前筛选范围内全部等待账户证据的已授权计划总数")
    invalid_plans: int = Field(description="当前筛选范围内全部失效固定计划总数")
    unknown_orders: int = Field(description="当前筛选范围内全部发送结果未知的在途原单总数")
    evidence_orders: int = Field(description="当前筛选范围内全部需补录证据的原单总数")
    failed_runs: int = Field(description="当前筛选范围内北京时间当日失败轮次总数")
    timed_out_runs: int = Field(description="当前筛选范围内北京时间当日超时轮次总数")
    units: int = Field(description="当前筛选范围内交易单元总数")
    active_units: int = Field(description="当前筛选范围内未归档活跃单元总数")
    active_unit_cash: Decimal = Field(
        description="活跃单元现金合计（元）；筛选模拟时统计模拟单元，筛选实盘或全部时仅统计实盘单元，不混算虚拟资金"
    )
    active_cash_units: int = Field(description="计入活跃单元现金合计的未归档单元数")
    active_workflows: int = Field(description="未归档工作流总数")
    running_workflows: int = Field(description="运行中（未归档且未暂停）工作流总数")


class PendingOverview(Form):
    """
    待处理首屏的单事务一致快照；一次只读事务同时汇总计划、待核对原单、异常轮次、关联目录与完整范围统计，消除跨接口撕裂。
    """

    pending_plans: tuple[Plan, ...] = Field(description="待确认固定计划，按截止时间升序，最多 200 条")
    authorized_plans: tuple[Plan, ...] = Field(description="等待账户证据的已授权计划，按截止时间升序，最多 200 条")
    invalid_plans: tuple[Plan, ...] = Field(description="最近失效固定计划，按原截止时间倒序，最多 6 条")
    unknown_orders: tuple[Order, ...] = Field(description="发送结果未知的在途原单，最多 200 条")
    evidence_orders: tuple[Order, ...] = Field(description="需补充证据的原单，最多 200 条")
    failed_runs: tuple[Run, ...] = Field(description="最近失败轮次，最近接纳在前，最多 50 条")
    timed_out_runs: tuple[Run, ...] = Field(description="最近超时轮次，最近接纳在前，最多 50 条")
    recent_runs: tuple[Run, ...] = Field(description="最近接纳的轮次，最多 6 条")
    units: tuple[Unit, ...] = Field(description="单元目录，供首屏展示名称与活跃单元资金，最多 200 条")
    workflows: tuple[Workflow, ...] = Field(description="工作流目录，供首屏展示名称，最多 200 条")
    counts: PendingCounts = Field(description="当前筛选条件下的完整范围计数，不受快照切片上限截断")
    environment: TradingEnvironment | None = Field(
        default=None, description="本份快照使用的交易环境筛选；为空表示全部环境"
    )
    refreshed_at: datetime = Field(description="本份快照的读取时刻")


class OverviewLiveAccount(Form):
    """
    真实证券账户四项资产概览；严格排除虚拟交易单元，未连接或证据/行情缺失时字段为空并附中文原因，绝不以零替代未知。
    """

    connected: bool = Field(description="实盘终端当前是否已连接且最近核验可用")
    terminal_state: Literal["available", "limited", "failed", "unknown"] = Field(description="实盘终端能力状态")
    status_reason: str | None = Field(default=None, description="终端未连接、受限或无核对基准时的中文说明")
    total_asset: Decimal | None = Field(
        default=None, description="实盘总资产（总现金加实盘持仓市值，单位元）；未知时为空"
    )
    total_asset_reason: str | None = Field(default=None, description="实盘总资产未知时的中文原因")
    available_cash: Decimal | None = Field(default=None, description="实盘账户推算可用资金（单位元）；未知时为空")
    available_cash_reason: str | None = Field(default=None, description="实盘可用资金未知时的中文原因")
    market_value: Decimal | None = Field(
        default=None, description="实盘持仓总市值（单位元）；零持仓为 0，持仓或行情未知时为空"
    )
    market_value_reason: str | None = Field(default=None, description="实盘持仓市值未知时的中文原因")
    daily_pnl: Decimal | None = Field(
        default=None, description="实盘当日盈亏（含老仓涨跌与当日实盘买卖及费用，单位元）；未知时为空"
    )
    daily_pnl_reason: str | None = Field(default=None, description="实盘当日盈亏未知时的中文原因")
    snapshot_received_at: datetime | None = Field(default=None, description="最近账户核对基准快照的采集时间")
    covered_through: date | None = Field(default=None, description="账户核对连续覆盖的北京时间交易日")


class OverviewCounts(Form):
    """
    工作台全范围工作状态统计，不受分页上限截断，与各对应业务页范围保持一致。
    """

    running_workflows: int = Field(description="运行中（未归档且未暂停）工作流总数")
    active_workflows: int = Field(description="未归档工作流总数")
    pending_plans: int = Field(description="全部待确认固定计划总数（跨实盘与模拟）")
    open_orders: int = Field(description="全部未完成原单总数（跟踪中加需补证据，跨实盘与模拟）")
    anomalies: int = Field(description="全部异常事项总数（结果未知原单加需补证据原单加当日失败与超时轮次）")
    unknown_orders: int = Field(description="发送结果未知的在途原单总数")
    evidence_orders: int = Field(description="需补充证据的原单总数")
    failed_runs: int = Field(description="北京时间当日失败轮次总数")
    timed_out_runs: int = Field(description="北京时间当日超时轮次总数")


class OverviewUnit(Form):
    """
    总览交易单元表行视图；口径与单元管理页相同范围（活跃单元、可用现金、持仓数及交易盈亏）保持一致。
    """

    unit_id: str = Field(description="交易单元稳定身份")
    name: str = Field(description="交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    archived: bool = Field(description="是否已归档")
    cash: Decimal = Field(description="单元现金余额（元）")
    reserved_cash: Decimal = Field(description="在途买入预占现金（元）")
    available_cash: Decimal = Field(description="单元可用资金（现金扣减在途预占，不低于零，单位元）")
    position_count: int = Field(description="当前仍有剩余份额的不同持仓证券只数")
    market_value: Decimal | None = Field(default=None, description="持仓市值（元）；无持仓为 0，缺行情时为空")
    total_asset: Decimal | None = Field(default=None, description="单元总资产（现金加持仓市值，元）；缺行情时为空")
    realized_pnl: Decimal = Field(description="已实现盈亏（卖出净收入扣已售含费成本，排除资金调整，单位元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="当前持仓浮动盈亏（元）；无持仓为 0，缺行情时为空")
    pnl: Decimal | None = Field(
        default=None, description="单元盈亏合计（已实现加浮动盈亏，排除资金调整，单位元）；缺行情时为空"
    )
    valuation_reason: str | None = Field(default=None, description="总资产或盈亏因缺少有效行情而未知时的中文说明")
    occupied_holding_quota: int = Field(description="已占用的持股名额数（持仓与在途买单去重）")
    max_holdings: int = Field(description="最大持股名额上限")
    has_blockers: bool = Field(description="是否存在待核对的账户差异阻断")
    submission_paused: bool = Field(description="虚拟单元重置后是否暂停接受新委托")


class OverviewFill(Form):
    """
    总览最近成交行视图，包含单元名称、方向、价格、数量及交易环境标识。
    """

    fill_id: str = Field(description="本地成交稳定身份")
    order_id: str = Field(description="所属本地原单身份")
    plan_id: str = Field(description="关联固定计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="成交证券")
    side: Side = Field(description="买卖方向")
    price: Decimal = Field(description="成交价（元）")
    shares: int = Field(description="成交股数")
    amount: Decimal = Field(description="成交金额（元）")
    fee: Decimal = Field(description="本次成交费用增量（元）")
    trading_date: date = Field(description="成交交易日（北京时间）")
    filled_at: datetime | None = Field(default=None, description="成交或观测时间；缺失时按交易日展示")


class WorkbenchOverview(Form):
    """
    工作台默认首页聚合快照：实盘四指标、全范围工作状态统计、可筛选交易单元表与最近成交。
    """

    live_account: OverviewLiveAccount = Field(description="真实证券账户四项资产指标及连接状态（严格排除虚拟单元）")
    counts: OverviewCounts = Field(description="全范围工作状态计数")
    units: tuple[OverviewUnit, ...] = Field(description="当前筛选范围内的活跃交易单元列表及估值")
    units_total: int = Field(description="当前筛选范围内活跃交易单元总数")
    recent_fills: tuple[OverviewFill, ...] = Field(description="按入账倒序排列的最近工作台成交记录")
    fills_total: int = Field(description="工作台全部已入账成交总数")
    environment: TradingEnvironment | None = Field(default=None, description="交易单元表使用的环境筛选；为空表示全部")
    refreshed_at: datetime = Field(description="本次聚合读取时刻")
