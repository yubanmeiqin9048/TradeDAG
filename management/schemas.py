"""
HTTP 专用请求及任务投影；所有字段说明进入 OpenAPI，错误不回显输入。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

Identifier = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")]
Money = Annotated[Decimal, Field(allow_inf_nan=False)]


class HttpModel(BaseModel):
    """
    禁止未知字段并隐藏原始输入，数值由业务所属模块复核。
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class FactorConfiguration(HttpModel):
    """
    因子参数保留原有数字或字符串输入，禁用项可无计算参数。
    """

    factor_id: str = Field(description="已注册因子的唯一标识")
    enabled: bool = Field(description="是否启用本因子")
    parameters: dict[str, Money] = Field(description="显式有限参数，不补业务默认值")


class BudgetConfiguration(HttpModel):
    """
    预算本金与账户现金分开；费率为小数比例，滑点为百分数。
    """

    budget_yuan: Money = Field(description="股池持续预算本金，单位元")
    allocation: Literal["equal_cash", "slots"] = Field(description="等分现金或固定槽位分配")
    slots: int | None = Field(default=None, description="槽位数，槽位模式必须提供")
    commission_rate: Money = Field(description="佣金费率，小数比例")
    minimum_commission_yuan: Money = Field(description="最低佣金，单位元")
    transfer_rate: Money = Field(description="过户费率，小数比例")
    fee_basis: str = Field(description="费用估算的明确依据")
    buy_slippage_pct: Money = Field(default=Decimal(0), description="买入滑点，百分数")


class TimedSell(HttpModel):
    """
    成交日为第零日，到期时刻使用北京时间。
    """

    trading_days: int = Field(description="买入成交日后的持有交易日数")
    submit_time: str = Field(description="北京时间 HH:MM，发送时刻不包含15:00")


class SellConfiguration(HttpModel):
    """
    空值表示未启用该条件，多个命中条件共用一份卖单。
    """

    take_profit_pct: Money | None = Field(default=None, description="止盈阈值，百分数")
    stop_loss_pct: Money | None = Field(default=None, description="止损阈值，百分数")
    max_holding_days: int | None = Field(default=None, description="持有交易日上限")
    timed: TimedSell | None = Field(default=None, description="定日定时卖出条件")
    sell_slippage_pct: Money = Field(default=Decimal(0), description="卖出滑点，百分数")
    auction_discount_pct: Money | None = Field(default=None, description="竞价折价，百分数，空值不授权竞价")


class CombinationConfiguration(HttpModel):
    """
    组合使用池内稳定标识，保存不开放交易权限。
    """

    combination_id: Identifier = Field(description="股池内稳定组合标识")
    source: str = Field(description="外部策略标识")
    polling_enabled: bool = Field(description="是否参加该组合的候选轮询")
    polling_start: str = Field(description="北京时间 HH:MM，包含开始")
    polling_end: str = Field(description="北京时间 HH:MM，不包含结束")
    polling_interval_seconds: int = Field(description="轮询间隔，单位秒")
    selection_plan: Identifier = Field(default="configured", description="该组合使用的选股方案")


class PoolConfiguration(HttpModel):
    """
    整体替换股池业务配置，非法值不激活新版本。
    """

    name: str = Field(description="股池显示名称")
    source: str = Field(description="选股来源标识")
    processing_order: int = Field(description="全股池处理顺序")
    polling_enabled: bool = Field(description="是否参加自动候选轮询")
    polling_start: str = Field(description="北京时间 HH:MM，轮询起点包含")
    polling_end: str = Field(description="北京时间 HH:MM，轮询终点不包含")
    polling_interval_seconds: int = Field(description="轮询间隔，单位秒")
    sort: Literal["source", "open_rise_asc", "open_rise_desc"] = Field(description="来源顺序或统一开盘涨幅排序")
    factors: list[FactorConfiguration] = Field(default_factory=list, description="有序因子配置，不短路计算")
    buying: BudgetConfiguration | None = Field(default=None, description="买入预算和费用，空值不授权买入")
    selling: SellConfiguration | None = Field(default=None, description="持仓卖出条件")
    selection_plan: Identifier = Field(default="configured", description="当前组合使用的选股方案")
    combinations: list[CombinationConfiguration] | None = Field(
        default=None, description="已保存组合；空数组表示不启用任何组合，空值为旧单组合配置"
    )


class OperationRequest(HttpModel):
    """
    人工一次操作；pool_poll 仅能由可信调度入口提交。
    """

    request_id: Identifier = Field(description="客户端先持久保存的防重请求标识")
    action: Literal[
        "status_check",
        "pull_and_screen",
        "buy_check",
        "sell_check",
        "order_query",
        "order_cancel",
        "order_retry",
        "sell_resume",
        "pool_poll",
    ] = Field(description="人工动作，内部名称由管理适配")
    target_id: str | None = Field(default=None, description="股池或原单标识，状态查询可为空")
    combination_id: Identifier | None = Field(default=None, description="本次操作指定的池内组合")


class TaskProgress(HttpModel):
    """
    浏览器轮询状态独立于原单受理和最终成交。
    """

    operation_id: str = Field(description="核心可靠操作标识，供进度 URL 查询")
    request_id: str = Field(description="原防重请求标识")
    action: str = Field(description="浏览器请求的动作名称")
    target_id: str | None = Field(description="原请求目标，人工重试保留原单")
    trigger: str = Field(description="人工或自动触发来源")
    automation_generation: int | None = Field(default=None, description="接收时自动授权代次")
    configuration_version: int = Field(description="任务固定的全局配置版本")
    configuration_snapshot: PoolConfiguration | None = Field(default=None, description="原业务快照，不含秘密或客户端")
    selection: dict[str, object] | None = Field(default=None, description="原选股方案版本和规则")
    combination_id: Identifier | None = Field(default=None, description="接纳时固定的池内组合")
    screening: dict[str, object] | None = Field(default=None, description="本轮有序买入候选与逐股审计")
    requested_date: date | None = Field(default=None, description="请求对应北京自然日期")
    batch_id: str | None = Field(default=None, description="本任务实际关联的候选批次")
    status: Literal["queued", "running", "completed", "blocked", "failed", "interrupted", "waiting"] = Field(
        description="浏览器执行状态，不表示原单最终结果"
    )
    error_code: str | None = Field(description="结构化错误分类，空值表示无分类错误")
    message: str = Field(description="中文阶段说明，不回显底层秘密")
    created_at: datetime | None = Field(description="可靠接收时间，历史未知保持空")
    updated_at: datetime | None = Field(description="最近保存原任务的时间，读取不刷新")


class FactorPresetRequest(HttpModel):
    """
    命名因子参数预设；应用时由客户端显式写入股池配置，不在运行时引用。
    """

    name: str = Field(min_length=1, max_length=40, description="预设名称")
    factor_id: str = Field(min_length=1, max_length=128, description="已注册因子标识")
    parameters: dict[str, Money] = Field(default_factory=dict, description="显式参数，不补业务默认值")
    note: str = Field(default="", max_length=200, description="用途说明")


class AutomationChange(HttpModel):
    """
    确认预览后的独立自动授权命令。
    """

    request_id: Identifier = Field(description="本次授权变更防重标识")
    side: Literal["buy", "sell"] = Field(description="独立买入或卖出侧")
    enabled: bool = Field(description="启用或关闭自动授权")
    preview_token: str | None = Field(default=None, description="启用所确认的当前预览标识")
    confirmed_pool_ids: list[str] = Field(default_factory=list, description="人工确认的完整股池范围")
    pool_id: Identifier | None = Field(default=None, description="本次授权的股池标识")
    combination_id: Identifier | None = Field(default=None, description="自动买入组合标识；卖出按股池不指定组合")


class AutomationSettings(HttpModel):
    """
    跟踪开关独立于自动买卖。
    """

    sell_interval_seconds: int = Field(ge=1, le=86400, description="自动卖出检查间隔，单位秒")
    order_tracking: bool = Field(description="是否独立跟踪已有委托")


class SourceSettingsUpdate(HttpModel):
    """
    API Key 为 None 表示保留，空字符串表示清除；超时按秒计。
    """

    api_key: SecretStr | None = Field(default=None, description="gushi.in API Key；留空保留原值")
    timeout_seconds: float = Field(gt=0, le=3600, description="选股来源总超时，单位秒")


class MarketSettingsUpdate(HttpModel):
    """
    主机和端口同时留空表示使用 eltdx 内置服务器列表。
    """

    host: str = Field(default="", max_length=255, description="行情服务器主机；留空使用默认列表")
    port: int | None = Field(default=None, ge=1, le=65535, description="行情服务器端口")


class TerminalSettingsUpdate(HttpModel):
    """
    启用时必须具备账户和绝对路径；账户留空表示保留已保存值。
    """

    configured: bool = Field(description="是否启用交易终端")
    account_id: SecretStr | None = Field(default=None, description="终端账户；留空保留原值")
    path: str = Field(default="", max_length=4096, description="xiadan.exe 绝对路径")
    timeout_seconds: float = Field(gt=0, le=3600, description="终端调用总超时，单位秒")


class FactorSettingsUpdate(HttpModel):
    """
    空目录表示不加载额外本地因子。
    """

    directory: str = Field(default="", max_length=4096, description="本地因子目录绝对路径")


class ProgramSettingsUpdate(HttpModel):
    """
    运行模式、操作超时和本机监听端口；修改后须重启。
    """

    mode: Literal["production", "simulation"] = Field(description="生产或模拟运行模式")
    operation_timeout_seconds: float = Field(gt=0, le=3600, description="单次操作总超时，单位秒")
    port: int = Field(ge=1024, le=65535, description="本机 Web 监听端口")


class LocalSettingsRequest(HttpModel):
    """
    设置页一次提交全部可编辑本机配置；分段保存仍由服务端原子完成。
    """

    source: SourceSettingsUpdate
    market: MarketSettingsUpdate
    terminal: TerminalSettingsUpdate
    factors: FactorSettingsUpdate
    program: ProgramSettingsUpdate


class FillEvidence(HttpModel):
    """
    原单逐笔人工核对，日期为实际成交日。
    """

    trade_id: str = Field(description="原始成交编号，保留前导零")
    trading_date: date = Field(description="实际成交日期")
    quantity: int = Field(ge=1, description="成交股数")
    amount_yuan: Money = Field(description="实际成交金额，元")
    fee_yuan: Money = Field(description="实际成交费用，元，必须已确认")


class ManualReconciliationRequest(HttpModel):
    """
    原单具体证据核对，成功不自动解除暂停。
    """

    request_id: Identifier = Field(description="核对证据防重标识")
    order_id: str = Field(description="本地原委托身份")
    contract_no: str = Field(description="券商准确合同号")
    trading_date: date = Field(description="原委托日期")
    final_status: Literal["filled", "cancelled", "rejected"] = Field(description="证据确认的最终状态")
    filled_quantity: int = Field(ge=0, description="累计成交股数")
    filled_amount_yuan: Money = Field(description="累计实际成交金额，元")
    filled_fee_yuan: Money = Field(description="累计实际成交费用，元")
    pool_id: str = Field(description="原股池归属")
    pool_quantity: int = Field(ge=0, description="核对后本池份额，股")
    source: str = Field(min_length=1, max_length=500, description="独立核对依据")
    fills: list[FillEvidence] = Field(default_factory=list, description="全部逐笔成交证据")


class ExternalFillAttribution(HttpModel):
    """
    外部逐笔成交只能归属账户外部，不创建系统股池份额。
    """

    stock_code: str = Field(pattern=r"^[0-9]{6}$", description="六位证券代码")
    original_order_date: date = Field(description="原委托日期")
    trading_date: date = Field(description="实际成交日期")
    contract_no: str = Field(description="准确券商合同号")
    trade_id: str = Field(description="原始成交编号")
    side: Literal["buy", "sell"] = Field(description="买卖方向")
    quantity: int = Field(ge=1, description="成交股数")
    amount_yuan: Money = Field(description="实际成交金额，元")
    fee_yuan: Money = Field(description="实际成交费用，元")
    ownership: Literal["account_external"] = Field(description="明确账户外部归属")


class ExternalReconciliationRequest(HttpModel):
    """
    完整历史范围的日常外部核对。
    """

    request_id: Identifier = Field(description="外部核对防重标识")
    stock_code: str = Field(pattern=r"^[0-9]{6}$", description="本次完整核对证券")
    history_start: date = Field(description="核对起日，包含")
    history_end: date = Field(description="核对止日，包含当前北京日期")
    source: str = Field(min_length=1, max_length=500, description="完整逐笔核对依据")
    external_fills: list[ExternalFillAttribution] = Field(description="完整账户外部逐笔声明")


class ResumeRequest(HttpModel):
    """
    明确范围恢复，不能启用自动授权。
    """

    request_id: Identifier = Field(description="恢复防重标识")
    scope: str = Field(
        pattern=r"^(account|stock:[0-9]{6}|sell:[a-zA-Z0-9_-]+:[0-9]{6})$", description="账户、证券或本池卖出暂停范围"
    )


class RecoveryCatchupRequest(HttpModel):
    """
    新格式副本详细补核，不能只用总量证明无差异。
    """

    request_id: Identifier = Field(description="补核防重标识")
    recovery_id: str = Field(description="可信恢复来源标识")
    confirmed_differences: list[list[str]] = Field(description="逐项确认的原差异身份数组")
    source: str = Field(min_length=1, max_length=500, description="完整补核依据")
    external_fills: list[ExternalFillAttribution] = Field(default_factory=list, description="账户外部逐笔补核声明")


class TimeRecoveryRequest(HttpModel):
    """
    人工确认北京日期、阶段及原日历依据后恢复。
    """

    request_id: Identifier = Field(description="时间恢复防重标识")
    scope: Literal["clock", "calendar"] = Field(description="仅恢复指定时间或日历范围")
    confirmed_date: date = Field(description="人工确认当前北京自然日期")
    confirmed_phase: Literal[
        "opening_auction", "opening_gap", "morning", "lunch", "afternoon", "closing_auction", "closed"
    ] = Field(description="人工确认当前实际交易阶段")
    source: str = Field(min_length=1, max_length=500, description="非空独立核验依据")


class ImplementationIdentity(HttpModel):
    """
    新验收可选可信上下文，不从旧布尔值猜生产身份。
    """

    implementation_id: str = Field(description="实际实现标识")
    version: str = Field(description="实际实现精确版本")
    simulated: bool = Field(default=False, description="是否明确模拟实现")


class AcceptanceScope(HttpModel):
    """
    验收适用范围由独立证据明确声明。
    """

    exchange: Literal["SH", "SZ", "BJ"] = Field(description="显式交易所")
    board: Literal["main", "chinext", "star", "beijing"] = Field(description="显式板块")
    start: date = Field(description="适用日期起点，包含")
    end: date = Field(description="适用日期终点，包含")
    date_basis: str = Field(description="原生或已验证日期路径")
    rule_version: str = Field(description="明确规则版本")
    account_id: str = Field(description="完整绑定账户，仅写入证据，不在公开视图回显")


class AcceptanceRecord(HttpModel):
    """
    旧登记字段完整保留；无新上下文的登记只保留为离线非生产证据。
    """

    evidence_id: Identifier = Field(description="不可变验收证据身份")
    scope: Literal["source", "market", "terminal"] = Field(description="来源、市场或终端验收分类")
    key: str = Field(description="具体验收对象")
    item: str = Field(description="具体检查项")
    result: Literal["passed", "failed", "pending"] = Field(description="独立核验结果")
    verification: Literal["offline", "simulated", "online", "windows"] = Field(
        description="实际核验方式，离线不生产放行"
    )
    version: str = Field(min_length=1, max_length=200, description="证据适用实现版本")
    reference: str = Field(min_length=1, max_length=1000, description="独立证据引用")
    notes: str = Field(min_length=1, max_length=1000, description="核验说明，禁止填写秘密")
    verified_at: datetime | None = Field(default=None, description="原核验时间，缺失时记录本次登记时间")
    implementation: ImplementationIdentity | None = Field(default=None, description="独立声明的实际实现身份")
    capability: Literal["quote", "market_rules", "query", "submit", "cancel", "recovery"] | None = Field(
        default=None, description="独立验收的实际能力"
    )
    applicability: AcceptanceScope | None = Field(default=None, description="独立明确的适用范围")
    reviewed_by: str = Field(default="", description="独立核验者身份，空值不生产放行")
