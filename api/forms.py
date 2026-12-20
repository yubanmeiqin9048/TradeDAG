"""
工作台 HTTP 专用请求与响应模型。
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr

from contracts.common import Subject
from contracts.data import Stamp
from contracts.execution import Order, Plan
from contracts.formulas import Definition, FormulaUse
from contracts.ledger import TradingEnvironment, Unit
from contracts.workbench import (
    Form,
    OverviewBuyPerformance,
    OverviewClosedTrade,
    OverviewDailyPnl,
    OverviewPerformanceSummary,
    OverviewRange,
    OverviewSecurityPerformance,
    OverviewUnitPerformance,
)
from contracts.workflows import Graph, GraphWarning, PortDescriptor, Run, Workflow


class SaveGraph(Form):
    """
    预期修订与整份草稿；保存时在同一事务校验修订身份，成功仅清理对应版本的草稿。
    """

    expected_revision_id: str = Field(description="客户端编辑时依据的修订身份")
    graph: Graph = Field(description="准备校验或保存的完整工作流草稿")
    draft_version: StrictInt | None = Field(
        default=None,
        ge=1,
        description="本次正式保存对应的草稿序号；仅清理不晚于该序号的草稿",
    )


class SaveDraft(Form):
    """
    自动暂存中的未完成画布草稿与单调序号。
    """

    base_revision_id: str = Field(description="草稿编辑所依据的底稿修订身份")
    draft_version: StrictInt = Field(ge=1, description="客户端单调递增的暂存序号，迟到序号不会覆盖更新内容")
    graph: Graph = Field(description="待暂存的工作流草稿，允许未完成或未接全连线")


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
    节点目录；声明节点类型、所属四类菜单、创建预设及默认端口契约，具体字段和取值见 Graph 中同 kind 的配置模式。
    """

    kind: str = Field(description="节点类型，对应 Node.config.kind")
    name: str = Field(description="节点类型中文名")
    category: Literal["trigger", "fetch", "process", "action"] = Field(
        description="画布菜单分类：trigger 触发、fetch 获取、process 处理、action 执行"
    )
    input_types: tuple[str, ...] = Field(description="允许的集合类型")
    ports: tuple[PortDescriptor, ...] = Field(description="节点默认声明的输入与输出端口契约")
    preset: str | None = Field(
        default=None,
        description="同一节点类型的创建预设标识；例如交易节点（trade）提供 buy、sell、rebalance 三个创建入口",
    )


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
    新建单元时指定最大持股数与可选单股最大仓位上限。
    """

    max_holdings: int = Field(ge=1, description="最大持股数")
    max_single_position_pct: Decimal | None = Field(
        default=None,
        gt=0,
        le=1,
        description="可选单股最大仓位比例（0 < pct <= 1，如 0.30 表示 30%）；为空表示不限",
    )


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


class WorkbenchOverview(Form):
    """
    总览交易数据分析看板聚合快照：核心绩效 KPI、收益曲线与每日盈亏、每笔平仓收益、历史买入收益与单元/标的归因。
    """

    counts: OverviewCounts = Field(description="全范围工作状态计数（用于顶部紧凑待办脉搏）")
    summary: OverviewPerformanceSummary = Field(description="当前筛选范围内的核心交易绩效指标汇总")
    equity_curve: tuple[OverviewDailyPnl, ...] = Field(description="按交易日升序排列的每日盈亏与累计收益曲线")
    closed_trades: tuple[OverviewClosedTrade, ...] = Field(description="按卖出日倒序排列的每笔平仓收益明细")
    buy_records: tuple[OverviewBuyPerformance, ...] = Field(description="按买入日倒序排列的历史买入归因收益明细")
    unit_stats: tuple[OverviewUnitPerformance, ...] = Field(description="按交易单元汇总的收益归因排行")
    security_stats: tuple[OverviewSecurityPerformance, ...] = Field(description="按证券标的汇总的收益归因排行")
    environment: TradingEnvironment | None = Field(default=None, description="交易环境筛选；为空表示全部")
    range: OverviewRange = Field(default="all", description="统计时间范围：7d、30d、90d 或 all")
    refreshed_at: datetime = Field(description="本次聚合读取时刻")
