from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr
from tradedag_sdk.data import Stamp
from tradedag_sdk.types import PositionKey, Problem, Security, Subject

from tradedag.advice.models import AdviceCapabilityStatus
from tradedag.backtest.models import (
    BacktestComparisonTarget,
    BacktestMatchingConfig,
    BacktestUnitOverride,
    BacktestWorkflowSelection,
)
from tradedag.formula.models import (
    BatchTrialItem,
    BatchTrialResponse,
    Definition,
    ExpressionValue,
    FieldNamespace,
    FormulaInputRequirement,
    FormulaUse,
    FormulaValidation,
    KlineInput,
    ValueSpec,
    ValueUnit,
)
from tradedag.kernel.types import ChangeTopic, Form, HistoricalApproximations
from tradedag.trading.models import (
    BuySizingMode,
    FeeRule,
    Order,
    OverviewDailyPnl,
    OverviewDetailTotals,
    OverviewDistributions,
    OverviewExecutionFunnel,
    OverviewFilterOptions,
    OverviewPerformanceSummary,
    OverviewRange,
    Plan,
    Pricing,
    PricingMode,
    RebalanceSizingMode,
    SellSizingMode,
    TradeAction,
    TradeSizing,
    TradeSizingMode,
    TradingEnvironment,
    Unit,
)
from tradedag.workflow.environments.dry_run import DryRunEventInput
from tradedag.workflow.models import (
    ConfirmationRule,
    DryRunSourceKind,
    EntrySchedule,
    Graph,
    GraphWarning,
    NodeConfig,
    PortDescriptor,
    Run,
    Workflow,
)


class RetentionSettingsInput(Form):
    """
    更新工作台运行明细保留策略的请求正文。
    """

    detail_retention_days: StrictInt | None = Field(
        default=30,
        ge=1,
        description="普通逐股中间明细保留天数（正整数）；为空表示永久保留",
    )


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


class DryRunRequest(Form):
    """
    工作流试运行请求：支持整图、单入口或局部运行到指定节点，支持草稿或正式修订来源。
    """

    graph: Graph = Field(description="待试运行的工作流图（草稿或正式修订）")
    source_kind: DryRunSourceKind = Field(default="draft", description="试运行来源：draft 草稿，revision 正式修订")
    session_id: StrictStr = Field(min_length=1, description="编辑会话隔离的临时调试会话标识")
    entry_id: str | None = Field(
        default=None,
        description="目标入口标识；传 'all' 分别独立预览全部入口；省略时若唯一入口覆盖目标节点则自动选用",
    )
    target_node_id: str | None = Field(
        default=None,
        description="局部试运行目标节点标识；仅校验目标及其全部上游依赖（含汇合必需输入）",
    )
    event_sample: DryRunEventInput | None = Field(
        default=None,
        description="单入口事件试运行样本；省略时默认取最近一条匹配真实记录",
    )
    event_samples: dict[str, DryRunEventInput] = Field(
        default_factory=dict,
        description="全部入口预览时按入口标识提供的事件样本映射",
    )


class DryRunResetRequest(Form):
    """
    重置指定试运行调试会话临时状态的请求。
    """

    session_id: StrictStr = Field(min_length=1, description="待重置的临时调试会话标识")


class CanvasReplayRequest(Form):
    """
    启动工作流画布回放会话的请求参数：支持直接提交当前未保存画布草稿或指定已保存修订。
    """

    source_kind: Literal["draft", "revision"] = Field(
        default="draft",
        description="回放来源：draft 工作流草稿，revision 已保存工作流修订",
    )
    graph: Graph | None = Field(
        default=None,
        description="可选直接传入的当前画布草稿图；省略时按 revision_id 或服务端暂存草稿/当前修订加载",
    )
    revision_id: str | None = Field(
        default=None,
        description="可选指定回放的工作流修订标识或草稿依据的底稿修订标识",
    )
    session_id: str | None = Field(
        default=None,
        description="可选客户端回放会话标识；同标识重跑时原地覆盖旧临时回放会话",
    )
    start_date: date = Field(description="回放起始自然日（含）")
    end_date: date = Field(description="回放结束自然日（含，不得晚于当前自然日）")
    unit_overrides: dict[str, BacktestUnitOverride] = Field(
        default_factory=dict,
        description="按交易单元标识覆写回测单元初始资金与普通股票/场内 ETF 费用规则",
    )
    manual_schedules: dict[str, tuple[str, ...]] = Field(
        default_factory=dict,
        description="按手动触发入口标识可选指定的每日模拟触发北京时间列表（格式 HH:MM:SS）",
    )
    matching: BacktestMatchingConfig = Field(
        default_factory=BacktestMatchingConfig,
        description="回测撮合模式、缺分笔策略、滑点与成交量参与比例上限配置",
    )
    approximations: HistoricalApproximations = Field(
        default_factory=HistoricalApproximations,
        description="历史近似开关（盘口档位定价近似默认开启，静态属性与非时点选股目录近似默认关闭）",
    )


class CanvasReplayCancelRequest(Form):
    """
    协作取消工作流在途画布回放执行的请求参数。
    """

    session_id: str | None = Field(
        default=None,
        description="可选指定目标画布回放会话标识；省略时取消该工作流当前全部在途画布回放",
    )


class BacktestPreviewRequest(Form):
    """
    新建正式回测前提取多工作流关联回测单元与手动触发入口的预览请求。
    """

    workflows: tuple[BacktestWorkflowSelection, ...] = Field(
        min_length=1,
        description="选定的 1..N 张已保存交易工作流及其可选固定修订选择列表",
    )


class CreateBacktestRequest(Form):
    """
    创建并启动单工作流或多工作流协同后台异步历史回测任务的请求参数。
    """

    name: str | None = Field(default=None, description="可选回测报告名称；省略时按工作流名称与日期区间自动生成")
    notes: str = Field(default="", description="可选回测报告备注说明")
    workflows: tuple[BacktestWorkflowSelection, ...] = Field(
        min_length=1,
        description="选定的 1..N 张已保存交易工作流及其可选固定修订选择列表",
    )
    start_date: date = Field(description="回测起始自然日（含）")
    end_date: date = Field(description="回测结束自然日（含，不得晚于当前自然日）")
    benchmark: str = Field(
        default="SH000300",
        description="对比基准指数或场内 ETF 代码（默认沪深 300 SH000300）",
    )
    unit_overrides: dict[str, BacktestUnitOverride] = Field(
        default_factory=dict,
        description="按回测单元标识覆写初始资金与普通股票/场内 ETF 费用规则",
    )
    manual_schedules: dict[str, tuple[str, ...]] = Field(
        default_factory=dict,
        description="按 workflow_id:entry_id（单工作流也可仅传 entry_id）指定的手动入口每日模拟触发北京时间列表",
    )
    matching: BacktestMatchingConfig = Field(
        default_factory=BacktestMatchingConfig,
        description="回测撮合模式、缺分笔降级策略、滑点与成交量参与比例上限配置",
    )
    approximations: HistoricalApproximations = Field(
        default_factory=HistoricalApproximations,
        description="三项显式历史近似开关",
    )
    retain_all_node_traces: bool = Field(
        default=False,
        description="是否落盘全量无交易动作轮次的逐股中间节点明细（默认仅永久保存有交易动作轮次的逐股明细）",
    )


class UpdateBacktestReportRequest(Form):
    """
    重命名历史回测报告或修改备注说明的请求。
    """

    name: str | None = Field(default=None, description="新报告名称；省略时保持原名称")
    notes: str | None = Field(default=None, description="新备注说明；省略时保持原备注")


class SaveCanvasReplayReportRequest(Form):
    """
    将现有画布回放临时会话一键持久化转存为正式回测报告的可选元数据。
    """

    name: str | None = Field(default=None, description="可选正式报告名称；省略时自动生成")
    notes: str = Field(default="", description="可选正式报告备注说明")
    benchmark: str = Field(default="SH000300", description="对比基准指数或场内 ETF 代码（默认 SH000300）")


class CompareBacktestsRequest(Form):
    """
    并排对比 2 至 5 个已完成报告的组合或单元视角。targets 与 report_ids 二选一。
    """

    targets: tuple[BacktestComparisonTarget, ...] | None = Field(
        default=None,
        min_length=2,
        max_length=5,
        description="按展示顺序选择同一份或不同报告的组合与单元，每个视角只能选择一次",
    )
    report_ids: tuple[str, ...] | None = Field(
        default=None,
        min_length=2,
        max_length=5,
        description="仅比较组合时可直接传入 2 至 5 份已完成报告的标识",
    )
    benchmark: str | None = Field(
        default=None,
        description="可选统一对比基准指数或场内 ETF 代码；省略时采用首份报告锁定的对比基准",
    )


class BatchDeleteBacktestsRequest(Form):
    """
    批量删除多份已终结历史回测报告的请求。
    """

    report_ids: tuple[Annotated[str, Field(min_length=1)], ...] = Field(
        min_length=1,
        description="待删除的回测报告标识列表，须均为已终结状态",
    )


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
    节点目录；声明节点类型、所属四类菜单、默认端口契约及新建节点默认配置。
    """

    kind: str = Field(description="节点类型，对应 Node.config.kind")
    name: str = Field(description="节点类型中文名")
    category: Literal["trigger", "fetch", "process", "action"] = Field(
        description="画布菜单分类：trigger 触发、fetch 获取、process 处理、action 执行"
    )
    input_types: tuple[str, ...] = Field(description="允许的集合类型")
    ports: tuple[PortDescriptor, ...] = Field(description="节点默认声明的输入与输出端口契约")
    default_config: NodeConfig = Field(description="新建该类型节点时的默认配置模板")


class AvailableFieldsRequest(Form):
    """
    查询草稿图指定节点和端口处可用业务字段的请求。
    """

    graph: Graph = Field(description="当前编辑器中的工作流草稿图，允许未搭建完整")
    node_id: str = Field(min_length=1, description="目标节点身份")
    port_id: str | None = Field(default=None, description="可选输入端口身份")
    query: str = Field(default="", description="按中文名称、字段标识或来源模糊搜索关键词")
    field_index: int | None = Field(
        default=None,
        ge=0,
        description="编辑计算节点第 field_index 项时，仅包含此前已定义的同节点计算字段",
    )


class AvailableField(Form):
    """
    面向用户展示与插入的单个可用字段描述；仅在异源同名冲突时标明来源节点。
    """

    namespace: FieldNamespace = Field(description="字段命名空间")
    field: str = Field(description="字段标识或命名计算字段名")
    label: str = Field(description="字段业务名称（无冲突时不带来源前缀）")
    display_label: str = Field(description="展示名称；存在异源同名冲突时附加来源节点名称")
    category: Literal[
        "market",
        "source",
        "advice",
        "watchlist",
        "unit",
        "position",
        "trade",
        "open_order",
        "sort",
        "event",
        "computed",
    ] = Field(description="业务分组")
    unit: ValueUnit = Field(description="展示与输入单位提示")
    expression_token: str = Field(description="可直接插入内联表达式的标识文本")
    source_node_id: str | None = Field(default=None, description="来源计算节点身份")
    source_label: str | None = Field(default=None, description="仅异源同名冲突时提供的来源名称")
    disambiguate_source: bool = Field(default=False, description="是否存在异源同名冲突")
    supports_security_override: bool = Field(default=False, description="是否支持指定参考证券或指数")
    description: str = Field(default="", description="字段业务口径说明")


class AvailableFieldsResponse(Form):
    """
    指定节点处经搜索过滤后的可用业务字段列表。
    """

    node_id: str = Field(description="目标节点身份")
    fields: tuple[AvailableField, ...] = Field(description="可用字段列表")


class StaticFieldItem(Form):
    """
    工作台静态业务字段定义，由后端单一事实来源下发供前端渲染与离线推导复用。
    """

    namespace: FieldNamespace = Field(description="字段命名空间")
    field: str = Field(description="字段标识")
    label: str = Field(description="字段中文展示名称")
    category: Literal[
        "market",
        "source",
        "advice",
        "watchlist",
        "unit",
        "position",
        "trade",
        "open_order",
        "sort",
        "event",
        "computed",
    ] = Field(description="业务分组")
    unit: ValueUnit = Field(description="展示与输入单位提示")
    expression_token: str = Field(description="可直接插入内联表达式的标识文本")
    supports_security_override: bool = Field(default=False, description="是否支持指定参考证券或指数")
    description: str = Field(default="", description="字段业务口径说明")
    keywords: tuple[str, ...] = Field(default=(), description="用于中文业务补全检索的扩展关键词")


class FieldCatalogGroups(Form):
    """
    按业务上下文分组的静态字段目录。
    """

    market: tuple[StaticFieldItem, ...] = Field(description="行情与证券资料字段")
    source: tuple[StaticFieldItem, ...] = Field(description="选股来源字段")
    advice: tuple[StaticFieldItem, ...] = Field(description="外部仓位建议字段")
    watchlist: tuple[StaticFieldItem, ...] = Field(description="股票池入池快照字段")
    unit: tuple[StaticFieldItem, ...] = Field(description="交易单元字段")
    position: tuple[StaticFieldItem, ...] = Field(description="持仓字段")
    trade: tuple[StaticFieldItem, ...] = Field(description="当日与最近成交字段")
    open_order_summary: tuple[StaticFieldItem, ...] = Field(description="在途委托汇总字段")
    open_order_detail: tuple[StaticFieldItem, ...] = Field(description="在途委托明细字段")
    sort: tuple[StaticFieldItem, ...] = Field(description="上游排序结果字段")
    event: tuple[StaticFieldItem, ...] = Field(description="委托事件字段")


class FormulaFunctionItem(Form):
    """
    公式语言内置函数元数据。
    """

    name: str = Field(description="函数名")
    params: tuple[str, ...] = Field(description="参数占位名列表，长度即固定参数个数")
    min_params: int | None = Field(default=None, description="变长函数最少参数个数；固定参数函数为空")
    summary: str = Field(description="函数中文用途说明")


class FormulaFieldItem(Form):
    """
    公式语言内置字段元数据。
    """

    name: str = Field(description="字段标识符")
    group: Literal["history", "position", "facts", "extension"] = Field(description="字段分组")
    summary: str = Field(description="字段中文口径说明")
    keywords: tuple[str, ...] = Field(default=(), description="中文业务补全检索词")


class FormulaKeywordItem(Form):
    """
    公式语言内置逻辑关键字元数据。
    """

    name: str = Field(description="关键字标识")
    summary: str = Field(description="关键字中文说明")


class LanguageSnippetSpec(Form):
    """
    公式语言即时行情与证券资料编码补全条目（覆盖 DYNAINFO 与 FINANCE 编码）。
    """

    token: str = Field(description="可直接插入公式编辑器的代码片段，如 DYNAINFO(8)")
    group: str = Field(description="补全分组名称，如 即时行情 或 证券资料")
    label: str = Field(description="中文业务名称")
    description: str = Field(description="字段口径与单位说明")
    keywords: tuple[str, ...] = Field(default=(), description="用于中文业务补全检索的扩展关键词")


class FormulaLanguageCatalog(Form):
    """
    公式语言内置符号、函数签名、序列函数及编码目录。
    """

    history: tuple[str, ...] = Field(description="历史 K 线序列字段名")
    current_symbols: tuple[str, ...] = Field(description="非 DYNAINFO 编码的即时行情字段名")
    fact_symbols: tuple[str, ...] = Field(description="非 FINANCE 编码的证券资料字段名")
    position: tuple[str, ...] = Field(description="公式语言内置持仓字段名")
    event_fields: tuple[str, ...] = Field(description="逐日事件序列字段名")
    dynainfo_codes: tuple[int, ...] = Field(description="受支持的 DYNAINFO 整数编码")
    finance_codes: tuple[int, ...] = Field(description="受支持的 FINANCE 整数编码")
    arity: dict[str, int] = Field(description="函数名到固定参数个数的映射")
    variadic_min_arity: dict[str, int] = Field(description="变长函数名到最少参数个数的映射")
    text_functions: tuple[str, ...] = Field(description="接收文本字面量参数的函数名")
    series_functions: tuple[str, ...] = Field(description="依赖历史序列输入的窗口与序列函数名")
    functions: tuple[FormulaFunctionItem, ...] = Field(description="全部内置函数签名与说明")
    fields: tuple[FormulaFieldItem, ...] = Field(description="全部内置字段定义与说明")
    keywords: tuple[FormulaKeywordItem, ...] = Field(description="逻辑关键字列表")
    snippets: tuple[LanguageSnippetSpec, ...] = Field(
        default=(),
        description="公式语言 DYNAINFO 与 FINANCE 编码补全目录",
    )


class ReferenceIndexItem(Form):
    """
    常用参考指数条目。
    """

    market: Literal["SH", "SZ"] = Field(description="交易所代码")
    code: str = Field(description="六位指数代码")
    label: str = Field(description="展示名称")


class SecurityRulesCatalog(Form):
    """
    沪深普通 A 股、场内 ETF 与参考指数识别规则目录。
    """

    sh_stock_prefixes: tuple[str, ...] = Field(description="沪市普通 A 股三位代码前缀")
    sz_stock_prefixes: tuple[str, ...] = Field(description="深市普通 A 股三位代码前缀")
    sh_etf_prefixes: tuple[str, ...] = Field(description="沪市场内 ETF 三位代码前缀")
    sh_etf_suffix: str = Field(description="沪市场内 ETF 二级市场交易代码末位字符约束")
    sz_etf_prefixes: tuple[str, ...] = Field(description="深市场内 ETF 三位代码前缀")
    sh_index_prefixes: tuple[str, ...] = Field(description="沪市参考指数三位代码前缀")
    sz_index_prefixes: tuple[str, ...] = Field(description="深市参考指数三位代码前缀")
    reference_indices: tuple[ReferenceIndexItem, ...] = Field(description="常用参考指数列表")


class TradeRulesCatalog(Form):
    """
    交易数量模式、盘口定价限制及条件分流保留名称目录。
    """

    buy_sizing_modes: tuple[BuySizingMode, ...] = Field(description="买入节点支持的数量方式列表")
    sell_sizing_modes: tuple[SellSizingMode, ...] = Field(description="卖出节点支持的数量方式列表")
    rebalance_sizing_modes: tuple[RebalanceSizingMode, ...] = Field(description="调仓节点支持的数量方式列表")
    book_pricing_modes: tuple[PricingMode, ...] = Field(description="仅限连续竞价的盘口定价方式列表")
    route_reserved_port_ids: tuple[str, ...] = Field(description="条件分流节点保留端口身份列表")
    route_reserved_rule_names: tuple[str, ...] = Field(description="条件分流节点保留固定出口名称列表")


class TriggerDefaultsCatalog(Form):
    """
    触发节点默认超时与有效期秒数。
    """

    run_seconds: int = Field(description="默认最长轮次秒数")
    result_seconds: int = Field(description="默认实时结果有效秒数")
    plan_seconds: int = Field(description="默认固定计划有效秒数")


class NodeTemplatesCatalog(Form):
    """
    后端下发的节点模式切换模板、动态端口变体及默认输入口径，消除前端镜像默认配置与端口表。
    """

    default_inputs: KlineInput = Field(description="公式引用与内联表达式默认 K 线输入口径")
    default_recursive_window: int = Field(ge=1, description="递推或无界回看计算默认预热/回看窗口根数")
    default_confirmation: ConfirmationRule = Field(description="条件分流规则默认确认设置")
    trigger_defaults: TriggerDefaultsCatalog = Field(description="触发节点默认轮次/结果/计划秒数")
    schedules: dict[Literal["manual", "daily", "interval", "watchlist_event", "order_event"], EntrySchedule] = Field(
        description="各触发调度模式的默认模板"
    )
    trade_sizings: dict[TradeSizingMode, TradeSizing] = Field(description="各交易数量方式的默认模板")
    action_default_sizings: dict[TradeAction, TradeSizing] = Field(description="买入/卖出/调仓默认数量模板")
    pricings: dict[PricingMode, Pricing] = Field(description="各定价方式的默认模板")
    action_default_pricings: dict[TradeAction, Pricing] = Field(description="买入/卖出/调仓默认定价模板")
    set_ports: dict[Literal["union", "intersection", "difference"], tuple[PortDescriptor, ...]] = Field(
        description="集合运算节点按运算类型声明的端口列表"
    )
    trigger_ports: dict[Literal["timed", "event"], tuple[PortDescriptor, ...]] = Field(
        description="触发节点按定时/事件调度声明的端口列表"
    )
    route_fixed_ports: tuple[PortDescriptor, ...] = Field(description="条件分流节点固定的输入与兜底/不可计算端口声明")


class FieldCatalogResponse(Form):
    """
    运行时下发的静态业务字段、公式语言、事件主题、基础交易规则及节点目录/模板，避免前端硬编码或二次生成。
    """

    fields: FieldCatalogGroups = Field(description="按上下文分组的静态业务字段")
    language: FormulaLanguageCatalog = Field(description="公式语言符号与函数目录")
    change_topics: tuple[ChangeTopic, ...] = Field(description="SSE 变更事件流支持的全部主题")
    security_rules: SecurityRulesCatalog = Field(description="沪深普通 A 股、场内 ETF 与参考指数代码识别规则")
    trade_rules: TradeRulesCatalog = Field(description="交易数量、盘口定价与分流保留规则")
    node_types: tuple[NodeType, ...] = Field(description="15 类原生工作流节点目录（含端口契约与默认配置）")
    node_templates: NodeTemplatesCatalog = Field(description="节点模式切换模板与动态端口变体")


class GraphInspection(Form):
    """
    草稿图静态检查结果：同时返回收集到的校验问题与条件分流非阻断规则诊断警告。
    """

    valid: bool = Field(description="草稿图是否通过全部后端校验")
    issues: tuple[Problem, ...] = Field(default=(), description="后端收集到的全部校验问题")
    warnings: tuple[GraphWarning, ...] = Field(default=(), description="条件分流规则静态诊断警告，不阻止保存")


class InspectExpressionRequest(Form):
    """
    内联通达信表达式输入需求推导请求；按 AST 返回所需行情模式与是否需配置预热/回看窗口。
    """

    text: str = Field(min_length=1, description="待分析的内联表达式文本")
    external_variables: tuple[str, ...] = Field(default=(), description="当前节点上下文可用的外部业务字段名")


class BatchTrialRequest(Form):
    """
    单股、单份持仓或工作流当前输入集合的公式/表达式批量试算请求；不写数据库、不建轮次或计划。
    """

    mode: Literal["security", "holding", "collection"] = Field(
        description="试算范围：security 单股、holding 单份持仓、collection 当前集合"
    )
    securities: tuple[Security, ...] = Field(default=(), description="试算指定的证券列表")
    positions: tuple[PositionKey, ...] = Field(default=(), description="试算指定的持仓列表")
    workflow_id: str | None = Field(default=None, description="可选草稿所属工作流身份")
    graph: Graph | None = Field(default=None, description="可选工作流草稿图，用于按只读方式提取节点当前输入集合")
    node_id: str | None = Field(default=None, description="草稿中待试算的目标节点身份")
    field_index: int | None = Field(default=None, ge=0, description="若目标为计算节点，仅先求值此前字段供试算引用")
    definition: Definition | None = Field(default=None, description="待试算的公式定义（可为未保存草稿）")
    use: FormulaUse | None = Field(default=None, description="公式引用（输出、参数绑定、K 线口径与参考证券）")
    expression: ExpressionValue | None = Field(default=None, description="待试算的内联通达信表达式")
    value_spec: ValueSpec | None = Field(default=None, description="待试算的统一 ValueSpec")


class CopyUnit(Name):
    """
    创建时明确交易环境，只有虚拟单元可指定初始资金。
    """

    environment: TradingEnvironment = Field(description="实盘或模拟，创建后固定")
    initial_cash: Decimal | None = Field(default=None, ge=0, decimal_places=2, description="虚拟初始资金，默认一百万元")


class CreateUnit(CopyUnit):
    """
    新建单元时指定最大持股数、可选单股最大仓位上限与单元持久基准总仓位上限。
    """

    max_holdings: int = Field(ge=1, description="最大持股数")
    max_single_position_pct: Decimal | None = Field(
        default=None,
        gt=0,
        le=1,
        description="可选单股最大仓位比例（0 < pct <= 1，如 0.30 表示 30%）；为空表示不限",
    )
    base_position_limit_pct: Decimal = Field(
        default=Decimal(1),
        ge=0,
        le=1,
        description="单元持久基准总仓位比例上限（0 <= pct <= 1，默认 1 表示 100% 满仓，0 表示仅允许卖出）",
    )
    fee_rule: FeeRule | None = Field(
        default=None, description="可选虚拟单元初始费用规则；为空时采用默认模拟费用规则，实盘单元不可指定"
    )


class SetDailyPositionLimit(Form):
    """
    手动设置交易单元单交易日临时总仓位比例上限的请求正文。
    """

    position_limit_pct: Decimal = Field(
        ge=0,
        le=1,
        description="单交易日临时总仓位比例上限（0 <= pct <= 1，如 0.5 表示 50%，0 表示仅允许卖出）",
    )


class TodayPositionAdvice(Form):
    """
    当前仓位建议能力选用状态与目标北京交易日建议仓位只读快照。
    """

    status: AdviceCapabilityStatus = Field(description="当前仓位建议插件选用与运行状态")
    trading_date: date = Field(description="本次查询对应的目标北京交易日")
    read_status: Literal["unselected", "unavailable", "complete", "pending", "failed"] = Field(
        description="当日仓位建议读取状态：unselected 未选用、unavailable 不可用、complete 已就绪、pending 等待发布、failed 读取失败"
    )
    position_pct: Decimal | None = Field(
        default=None,
        description="已就绪时的外部建议总仓位比例（0..1）；未就绪或未选用时为空",
    )
    snapshot_id: str | None = Field(default=None, description="已确认仓位建议快照标识")
    available_at: datetime | None = Field(default=None, description="外部建议生效可见时刻")
    received_at: datetime | None = Field(default=None, description="最近一次外部观测完成时刻")
    next_check_at: datetime | None = Field(default=None, description="等待发布时的建议下次检查时刻")
    cutoff: datetime | None = Field(default=None, description="本次或来源声明的读取截止时刻")
    problem: Problem | None = Field(default=None, description="等待重试或失败时的脱敏原因说明")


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
    failed_runs: tuple[Run, ...] = Field(description="北京时间当日失败轮次，最近接纳在前，最多 50 条")
    timed_out_runs: tuple[Run, ...] = Field(description="北京时间当日超时轮次，最近接纳在前，最多 50 条")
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
    总览交易数据分析看板轻量聚合快照：工作脉搏、核心绩效与仓位汇总、每日曲线、行为分布、执行漏斗、下钻筛选项与明细总数；
    大表（当前持仓、历史买入、每笔平仓、多维归因）通过独立分页端点按需拉取，避免单次返回全量明细。
    """

    counts: OverviewCounts = Field(description="全范围工作状态计数（用于顶部紧凑待办脉搏）")
    summary: OverviewPerformanceSummary = Field(description="当前筛选范围内的核心交易绩效、今日盈亏与仓位结构汇总")
    equity_curve: tuple[OverviewDailyPnl, ...] = Field(description="按交易日升序排列的每日盈亏、回撤与累计收益曲线")
    distributions: OverviewDistributions = Field(description="单笔收益、持有交易日、买入时段、星期与月度分布统计")
    execution_funnel: OverviewExecutionFunnel = Field(description="交易意图至成交的执行转化漏斗与滑点分析")
    filters: OverviewFilterOptions = Field(description="当前可选的下钻筛选交易单元与工作流目录")
    detail_totals: OverviewDetailTotals = Field(description="各分页明细视图在当前筛选条件下的完整记录总数")
    environment: TradingEnvironment | None = Field(default=None, description="交易环境筛选；为空表示全部")
    range: OverviewRange = Field(default="all", description="统计时间范围：7d、30d、90d 或 all")
    unit_id: str | None = Field(default=None, description="可选交易单元下钻筛选")
    workflow_id: str | None = Field(default=None, description="可选工作流下钻筛选")
    trading_date: date | None = Field(default=None, description="可选单交易日下钻筛选")
    refreshed_at: datetime = Field(description="本次聚合读取时刻")


__all__ = [
    "AdjustCash",
    "AvailableField",
    "AvailableFieldsRequest",
    "AvailableFieldsResponse",
    "BacktestPreviewRequest",
    "BatchTrialItem",
    "BatchTrialRequest",
    "BatchTrialResponse",
    "CanvasReplayCancelRequest",
    "CanvasReplayRequest",
    "CompareBacktestsRequest",
    "CopyUnit",
    "CreateBacktestRequest",
    "CreateUnit",
    "CurrentCycle",
    "DryRunRequest",
    "DryRunResetRequest",
    "FieldCatalogGroups",
    "FieldCatalogResponse",
    "FormulaFieldItem",
    "FormulaFunctionItem",
    "FormulaInputRequirement",
    "FormulaKeywordItem",
    "FormulaLanguageCatalog",
    "FormulaValidation",
    "GraphInspection",
    "InspectExpressionRequest",
    "KlineInput",
    "LanguageSnippetSpec",
    "Name",
    "NodeTemplatesCatalog",
    "NodeType",
    "OverviewCounts",
    "PendingCounts",
    "PendingOverview",
    "Permission",
    "PluginConfigUpdate",
    "ReferenceIndexItem",
    "ResetSimulation",
    "RetentionSettingsInput",
    "ReturnCash",
    "SaveCanvasReplayReportRequest",
    "SaveDraft",
    "SaveGraph",
    "SecurityRulesCatalog",
    "SetDailyPositionLimit",
    "Stamp",
    "StaticFieldItem",
    "Subject",
    "TodayPositionAdvice",
    "TradeRulesCatalog",
    "Trigger",
    "TriggerDefaultsCatalog",
    "UpdateBacktestReportRequest",
    "WorkbenchOverview",
]
