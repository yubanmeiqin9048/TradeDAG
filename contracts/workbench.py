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


class OverviewPerformanceSummary(Form):
    """
    总览交易数据分析核心绩效汇总；涵盖收益、胜率、盈亏比、每笔均收益、最大回撤、交易笔数与当前持仓浮盈亏。
    """

    realized_pnl: Decimal = Field(description="选定范围内已实现净收益（元，已扣买卖费用，排除资金调整）")
    unrealized_pnl: Decimal | None = Field(
        default=None, description="当前活跃持仓浮动盈亏（元）；无持仓为 0，缺行情时为空"
    )
    unrealized_pnl_pct: Decimal | None = Field(
        default=None, description="当前活跃持仓浮动盈亏百分比（%）；零成本或缺行情时为空"
    )
    total_pnl: Decimal | None = Field(default=None, description="综合总收益（已实现加当前浮盈亏，元）；缺行情时为空")
    total_fees: Decimal = Field(description="选定范围内累计交易费用（元）")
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
        default=None, description="盈亏比/利润因子（总盈利除以总亏损绝对值）；无亏损平仓时为空"
    )
    avg_win: Decimal | None = Field(default=None, description="单笔盈利平仓平均收益（元）；无盈利平仓时为空")
    avg_loss: Decimal | None = Field(default=None, description="单笔亏损平仓平均亏损（元，负数）；无亏损平仓时为空")
    best_trade_pnl: Decimal | None = Field(default=None, description="单笔最大平仓收益（元）；无平仓时为空")
    worst_trade_pnl: Decimal | None = Field(default=None, description="单笔最小平仓收益（元）；无平仓时为空")
    max_drawdown: Decimal = Field(description="选定范围内累计已实现收益曲线最大回撤金额（元，非负）")
    avg_holding_days: Decimal | None = Field(default=None, description="已平仓平均持有自然日天数；无可用记录时为空")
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
    按交易日聚合的已实现盈亏、累计收益曲线与回撤节点。
    """

    trading_date: date = Field(description="北京时间交易日")
    realized_pnl: Decimal = Field(description="当日已实现净收益（元）")
    cumulative_pnl: Decimal = Field(description="截至当日的累计已实现净收益（元）")
    drawdown: Decimal = Field(description="截至当日距历史峰值的回撤金额（元，非负）")
    buy_count: int = Field(description="当日买入笔数")
    sell_count: int = Field(description="当日平仓卖出笔数")
    fees: Decimal = Field(description="当日累计交易费用（元）")


class OverviewClosedTrade(Form):
    """
    单笔卖出平仓收益明细；按 FIFO 成本精确核算净收益、收益率与持有天数。
    """

    fill_id: str = Field(description="本地成交稳定身份")
    order_id: str = Field(description="所属本地原单身份")
    plan_id: str = Field(description="关联固定计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="成交证券")
    trading_date: date = Field(description="卖出成交交易日（北京时间）")
    buy_date: date | None = Field(default=None, description="对应 FIFO 买入交易日；源自外部调拨仓位时为空")
    holding_days: int | None = Field(default=None, description="持有自然日天数；无买入日时为空")
    shares: int = Field(description="卖出股数")
    cost: Decimal = Field(description="已售份额含费买入成本（元）")
    proceeds: Decimal = Field(description="扣除卖出费用后的卖出净额（元）")
    fee: Decimal = Field(description="本次卖出交易费用（元）")
    realized_pnl: Decimal = Field(description="本笔平仓净收益（元）")
    return_pct: Decimal | None = Field(default=None, description="本笔平仓收益率（%）；零成本时为空")


class OverviewBuyPerformance(Form):
    """
    历史买入批次的完整归因收益视图；追踪每笔买入的已卖出落袋收益、剩余持仓浮盈亏、总收益与持有天数。
    """

    fill_id: str = Field(description="买入成交稳定身份")
    order_id: str = Field(description="买入原单身份")
    plan_id: str = Field(description="买入计划身份")
    unit_id: str = Field(description="所属交易单元身份")
    unit_name: str = Field(description="所属交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    security: Security = Field(description="买入证券")
    bought_date: date = Field(description="买入成交交易日（北京时间）")
    bought_shares: int = Field(description="原始买入股数")
    avg_buy_price: Decimal = Field(description="含费买入均价（元/股，三位小数）")
    bought_cost: Decimal = Field(description="原始含费买入总成本（元）")
    status: Literal["open", "partial", "closed"] = Field(description="该笔买入当前状态：持仓中、部分卖出或已清仓")
    sold_shares: int = Field(description="截至目前已卖出股数")
    remaining_shares: int = Field(description="当前仍持有股数")
    last_price: Decimal | None = Field(default=None, description="当前现价（元）；已清仓或缺行情时为空")
    holding_days: int = Field(description="持有自然日天数（已清仓计至最后卖出日，未清仓计至今日）")
    realized_pnl: Decimal = Field(description="已卖出部分落袋净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="剩余持仓浮动盈亏（元）；已清仓为 0，缺行情时为空")
    total_pnl: Decimal | None = Field(default=None, description="该笔买入总收益（已实现加浮盈亏，元）；缺行情时为空")
    return_pct: Decimal | None = Field(default=None, description="该笔买入综合收益率（%）；缺行情或零成本时为空")
    valuation_reason: str | None = Field(default=None, description="剩余持仓缺现价时的中文原因")


class OverviewUnitPerformance(Form):
    """
    按交易单元汇总的收益归因与交易统计。
    """

    unit_id: str = Field(description="交易单元稳定身份")
    name: str = Field(description="交易单元名称")
    environment: TradingEnvironment = Field(description="交易环境：live（实盘）或 simulated（模拟）")
    buy_count: int = Field(description="选定范围内买入笔数")
    sell_count: int = Field(description="选定范围内平仓卖出笔数")
    win_rate_pct: Decimal | None = Field(default=None, description="平仓胜率（%）；无平仓时为空")
    realized_pnl: Decimal = Field(description="已实现净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="当前持仓浮动盈亏（元）；缺行情时为空")
    total_pnl: Decimal | None = Field(default=None, description="综合收益（元）；缺行情时为空")
    total_fees: Decimal = Field(description="选定范围内累计费用（元）")
    open_positions: int = Field(description="当前活跃持仓只数")
    valuation_reason: str | None = Field(default=None, description="因缺行情导致浮盈亏未知时的中文原因")


class OverviewSecurityPerformance(Form):
    """
    按证券标的汇总的收益排行与交易统计。
    """

    security: Security = Field(description="证券标的")
    buy_count: int = Field(description="选定范围内买入笔数")
    sell_count: int = Field(description="选定范围内平仓卖出笔数")
    win_rate_pct: Decimal | None = Field(default=None, description="平仓胜率（%）；无平仓时为空")
    realized_pnl: Decimal = Field(description="已实现净收益（元）")
    unrealized_pnl: Decimal | None = Field(default=None, description="当前持仓浮动盈亏（元）；缺行情时为空")
    total_pnl: Decimal | None = Field(default=None, description="综合收益（元）；缺行情时为空")
    valuation_reason: str | None = Field(default=None, description="因缺行情导致浮盈亏未知时的中文原因")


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
    通用插件目录中的单个插件快照；状态仅反映加载与启动结果，不代表外部服务可达。
    """

    plugin_id: str = Field(description="源码目录声明的插件唯一标识")
    name: str = Field(description="插件展示名称")
    version: str | None = Field(description="插件自身版本号；无法加载或未发现时为空")
    framework_version: int | None = Field(description="插件声明的通用框架主版本；无法加载或未发现时为空")
    state: Literal[
        "discovered",
        "incompatible",
        "unselected",
        "load_failed",
        "invalid_config",
        "start_failed",
        "available",
        "close_failed",
        "not_found",
    ] = Field(description="插件加载与启动生命周期状态")
    reason: str | None = Field(description="脱敏后的状态或失败说明")
    dependencies: tuple[str, ...] = Field(description="插件声明的第三方依赖列表，仅作安装提示")
    configurable: bool = Field(description="当前插件是否允许查看与保存配置")
    capabilities: tuple[PluginCapabilityView, ...] = Field(description="插件声明或被选中的各项能力状态")


class CapabilitySummaryView(Form):
    """
    宿主已注册能力的汇总状态与选择；区分插件自身启动状态与外部读取观测状态。
    """

    capability_id: str = Field(description="宿主注册的能力类型标识")
    name: str = Field(description="能力类型中文名")
    api_version: int = Field(description="宿主当前要求的能力接口主版本")
    selection: Literal["single", "multiple"] = Field(description="能力选择策略：单选或多选")
    active_selection: tuple[str, ...] = Field(description="本次启动时生效的插件标识列表；单选未选时为空列表")
    configured_selection: tuple[str, ...] = Field(description="已保存的插件标识列表；变更将在重启后生效")
    restart_required: bool = Field(description="该能力的选择或所选插件配置是否需要重启生效")
    plugin_state: Literal["unselected", "unavailable", "partial", "available"] = Field(
        description="所选插件的加载与启动汇总状态"
    )
    service_state: Literal["available", "limited", "failed", "unknown"] = Field(
        description="结合插件状态与最近外部观测的综合可用状态"
    )
    checked_at: datetime | None = Field(description="最近外部读取或核验时刻；尚无观测时为空")
    reason: str | None = Field(description="脱敏后的能力可用性或重启提示")


class PluginsOverview(Form):
    """
    通用插件管理页的完整快照，包含全部插件、能力汇总与全局重启提示。
    """

    plugins: tuple[PluginView, ...] = Field(description="已发现或已选用的全部插件状态列表")
    capabilities: tuple[CapabilitySummaryView, ...] = Field(description="宿主已注册能力的汇总状态与选择")
    restart_required: bool = Field(description="是否存在需重启工作台后才生效的插件配置或能力选择变更")
    directory_error: str | None = Field(default=None, description="读取插件目录失败时的脱敏提示；正常时为空")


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
    restart_required: bool = Field(description="该插件配置或选用状态相对启动时是否已变更，需要重启后生效")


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
