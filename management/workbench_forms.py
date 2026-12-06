"""
工作台管理表单及专用视图。业务资源直接使用 contracts，连接秘密只可写不可读。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt, StrictStr

from contracts.common import Problem, Security, Subject
from contracts.data import Stamp
from contracts.execution import Order, Plan
from contracts.formulas import Definition, FormulaUse
from contracts.ledger import AccountHolding, Unit
from contracts.workflows import Graph, Run, Workflow


class Form(BaseModel):
    """
    管理调用拒绝未知字段，不让调用方把草稿或数量混入确认命令。
    """

    model_config = ConfigDict(extra="forbid")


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
    单图显式切换真实提交许可。
    """

    authorized: bool = Field(description="是否允许从新轮次提交")


class Trigger(Form):
    """
    手动运行明确显示的保存修订；修订已变更则拒绝。
    """

    revision_id: str = Field(description="界面展示的已保存修订，不接受草稿")


class NodeType(Form):
    """
    节点目录；具体字段和取值见 Graph 中同 kind 的配置模式。
    """

    kind: str = Field(description="节点类型，对应 Node.config.kind")
    name: str = Field(description="节点类型中文名")
    input_types: tuple[str, ...] = Field(description="允许的集合类型")


class Validation(Form):
    """
    校验通过的结果；不通过返回带定位的 Problem。
    """

    valid: Literal[True] = Field(description="整份输入合法，尚未保存或提交")


class Preset(Form):
    """
    命名预设；应用时复制参数至节点。
    """

    preset_id: str = Field(description="稳定预设身份")
    formula_id: str = Field(description="当前公式身份")
    name: str = Field(description="预设名称")
    parameters: dict[str, float] = Field(description="实际参数值，不引用节点")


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


class ReturnCash(Form):
    """
    将交易单元内未预占现金转回未分配现金，不依赖完整现金核对通过。
    """

    amount: Decimal = Field(gt=0, description="拟转回未分配的现金金额，单位元，须精确到分")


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


class ConnectionSettings(Form):
    """
    可返回的非秘密连接设置。地址不得内嵌凭据，更新不隐式清除凭据。
    """

    endpoint: str = Field(description="不含凭据的 gushi HTTPS 根地址或 eltdx 主机:端口；eltdx 留空使用 SDK 默认主机")


class ConnectionView(ConnectionSettings):
    """
    连接视图只暴露凭据是否存在。
    """

    connection_id: Literal["gushi", "eltdx"] = Field(description="连接身份")
    credential_configured: bool = Field(description="已配置凭据，不代表真实连接通过")


class Credential(Form):
    """
    仅接收秘密；禁止回显、日志记录或随业务快照传递。
    """

    secret: SecretStr = Field(description="替换此连接的必要凭据", json_schema_extra={"writeOnly": True})


class ServiceStatus(Form):
    """
    各能力或内置服务分别展示最近证据，区分插件启动状态与外部读取状态，不以系统总门禁代替。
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
    单个插件的共享配置视图；敏感字段仅暴露是否已设置，绝不回显密文。
    """

    plugin_id: str = Field(description="插件唯一标识")
    name: str = Field(description="插件展示名称")
    fields: tuple[PluginConfigFieldView, ...] = Field(description="插件声明的全部配置字段元数据")
    values: dict[str, StrictStr | StrictInt | StrictBool] = Field(
        description="已保存的非敏感字段当前值，已补全声明的默认值；不含 secret 字段"
    )
    secrets: dict[str, bool] = Field(description="各 secret 字段是否已设置的布尔状态；绝不回显密文")
    restart_required: bool = Field(description="该插件配置或选用状态相对启动时是否已变更，需要重启后生效")


class PluginConfigUpdate(Form):
    """
    更新单个插件的共享配置；未包含或留空的 secret 字段保留原已保存值。
    """

    values: dict[str, StrictStr | StrictInt | StrictBool] = Field(
        description="按插件声明字段提交的配置键值；secret 字段留空或省略时保留原值"
    )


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


class TerminalConfiguration(Form):
    """
    选择一个已安装插件及其有限类型配置，不包含登录密码。
    """

    plugin_id: str = Field(description="启用的源码目录插件身份；保存后重启应用")
    values: dict[str, StrictStr | StrictInt | StrictBool] = Field(description="插件声明的配置字段和值")


class TerminalField(Form):
    """
    插件声明的通用配置字段。
    """

    key: str = Field(description="配置字段身份")
    label: str = Field(description="显示名称")
    kind: Literal["text", "path", "integer", "boolean", "choice", "secret"] = Field(description="通用控件类型")
    description: str = Field(description="填写说明")
    required: bool = Field(description="是否必填")
    choices: tuple[str, ...] = Field(description="可选文本值，仅用于 choice")
    default: str | int | bool | None = Field(default=None, description="未填写时采用的默认值；空表示没有默认值")


class TerminalPluginView(Form):
    """
    启动时发现的插件；不可加载的插件不阻止其他工作台功能。
    """

    plugin_id: str = Field(description="源码目录声明的插件身份")
    name: str = Field(description="插件名称")
    version: str | None = Field(description="插件自身版本；无法加载时为空")
    api_version: int | None = Field(description="插件接口主版本；无法加载时为空")
    available: bool = Field(description="接口兼容且成功加载")
    reason: str | None = Field(description="不可用原因，不回显驱动异常")
    fields: tuple[TerminalField, ...] = Field(description="插件配置字段")


class TerminalView(Form):
    """
    已保存配置及当前运行会话状态。
    """

    configuration: TerminalConfiguration = Field(description="已保存的插件配置")
    plugins: tuple[TerminalPluginView, ...] = Field(description="本次启动发现的插件")
    state: Literal["available", "limited", "failed", "unknown"] = Field(description="最近连接核验结果")
    reason: str | None = Field(description="受限原因或操作说明")
    checked_at: datetime | None = Field(description="最近账户核验时间")
    restart_required: bool = Field(description="保存配置与本次加载配置是否不同")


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


class PendingOverview(Form):
    """
    待处理首屏的单事务一致快照；一次只读事务同时汇总计划、待核对原单、异常轮次及关联目录，消除跨接口撕裂。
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
    refreshed_at: datetime = Field(description="本份快照的读取时刻")
