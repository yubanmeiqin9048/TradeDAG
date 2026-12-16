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
