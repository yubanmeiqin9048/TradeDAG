"""
P04 工作流、修订、轮次及完整节点结果的稳定合同。配置关联不是 DAG 中的连线。
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import EntryImpact, PositionKey, Problem, Security, Side, Subject
from .data import Stamp
from .formulas import (
    CompareCondition,
    Comparison,
    Condition,
    ConditionGroup,
    ConditionNode,
    ConstantValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaUse,
    SetStatKind,
    SetStatSummary,
    SetStatValue,
    ValueSpec,
    ValueUnit,
    iter_conditions,
    iter_value_spec_uses,
)
from .ledger import RiskConstraintValidity, TradingEnvironment, TradingMode
from .runtime import ReadTx
from .watchlists import WatchlistDiff, WatchlistMember, WatchlistWriteOperation

type BeijingTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")]
type PortDirection = Literal["in", "out"]
type PortDataType = Literal["stocks"]
type FlowMode = Literal["stocks", "control"]


@dataclass(frozen=True)
class PortDescriptor:
    """
    工作流节点输入或输出端口的统一身份契约；固定端口与动态端口共用此声明。
    端口身份由 port_id 唯一确定，不依赖显示名、画布位置或优先级。
    """

    port_id: Annotated[str, Field(description="节点内稳定的端口身份，不随显示名、位置或优先级变化")]
    direction: Annotated[PortDirection, Field(description="端口方向：输入或输出")]
    edge_kind: Annotated[Literal["start", "data"], Field(description="端口连接类型，分为启动连线和数据连线")]
    label: Annotated[str, Field(description="面向用户的端口展示名称，不承担身份")]
    data_types: Annotated[
        tuple[PortDataType, ...],
        Field(description="端口允许的集合类型，启动端口为空"),
    ] = ()
    min_edges: Annotated[int, Field(ge=0, description="合法保存所需的最小连线数")] = 0
    max_edges: Annotated[int | None, Field(ge=1, description="允许连接的最大连线数；为空表示不限")] = None
    dynamic: Annotated[bool, Field(description="是否为随节点配置动态增删的端口")] = False


@dataclass(frozen=True)
class ManualSchedule:
    """
    仅通过入口的立即运行命令启动。
    """

    mode: Annotated[Literal["manual"], Field(description="仅手动运行")]


@dataclass(frozen=True)
class DailySchedule:
    """
    每个交易日在指定的北京时间整秒启动；可配置多个时刻，重复时刻按精确到秒去重，仅触发一次。
    """

    mode: Annotated[Literal["daily"], Field(description="交易日指定时刻")]
    times: Annotated[
        tuple[BeijingTime, ...],
        Field(min_length=1, description="北京时间列表，每项格式为 HH:MM:SS，重复时刻按精确到秒仅触发一次"),
    ]


@dataclass(frozen=True)
class ScheduleWindow:
    """
    同一交易日内左闭右开的北京时间窗口。
    """

    start: Annotated[BeijingTime, Field(description="起点（含），格式为 HH:MM:SS")]
    end: Annotated[BeijingTime, Field(description="终点（不含），格式为 HH:MM:SS")]


@dataclass(frozen=True)
class IntervalSchedule:
    """
    各窗口分别从起点对齐，固定间隔以秒计。
    """

    mode: Annotated[Literal["interval"], Field(description="交易日窗口内固定间隔")]
    seconds: Annotated[int, Field(gt=0, strict=True, description="相邻格点间隔的正整数秒数")]
    windows: Annotated[tuple[ScheduleWindow, ...], Field(min_length=1, description="互不重叠的交易时间窗口")]


type WatchlistEventChange = Literal["joined", "removed"]
type OrderEventKind = Literal[
    "each_fill",
    "first_fill",
    "all_filled",
    "cancelled_remainder",
    "rejected_or_unsent",
    "any_terminal",
]
type OrderEventScope = Literal["current_workflow", "units"]
type UnitRiskEventChangeKind = Literal["mode_tightened", "cap_lowered", "any_tightening"]


@dataclass(frozen=True)
class WatchlistEventSchedule:
    """
    监听具名股票池的真实成员加入或移出事件，按单次操作同向合并触发独立轮次；仅刷新快照不触发。
    """

    mode: Annotated[Literal["watchlist_event"], Field(description="股票池成员变化事件触发")]
    watchlist_id: Annotated[str, Field(description="监听的具名股票池稳定标识")]
    change: Annotated[WatchlistEventChange, Field(description="监听的变化方向：joined 真实加入，removed 真实移出")]


@dataclass(frozen=True)
class OrderEventSchedule:
    """
    监听工作台管理原单的逐笔成交、首次成交或终结事件；默认限定本工作流，也可按节点、单元与方向筛选。
    """

    mode: Annotated[Literal["order_event"], Field(description="委托成交或终结事件触发")]
    event_kind: Annotated[
        OrderEventKind,
        Field(
            description="委托事件类型：each_fill 每笔成交、first_fill 首次成交、all_filled 全部成交、"
            "cancelled_remainder 已撤余量、rejected_or_unsent 拒单或确认未发送、any_terminal 任意终结"
        ),
    ]
    scope: Annotated[
        OrderEventScope,
        Field(description="监听范围：current_workflow 本工作流，units 指定交易单元"),
    ] = "current_workflow"
    node_ids: Annotated[tuple[str, ...], Field(description="可选来源交易节点标识筛选；空表示不限节点")] = ()
    unit_ids: Annotated[tuple[str, ...], Field(description="可选交易单元标识筛选；scope=units 时至少选一个单元")] = ()
    side: Annotated[Side | None, Field(description="可选买卖方向筛选；为空表示买卖均可")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnitRiskEventSchedule:
    """
    监听目标交易单元最终生效风控状态的收紧变化（模式变严或总仓位上限下调）；
    单一来源变更但未改变最终生效结果时不触发，触发轮次输出目标单元当前持仓集合与变化/超仓事实。
    """

    mode: Annotated[Literal["unit_risk_event"], Field(description="单元风控变化事件触发")]
    unit_ids: Annotated[
        tuple[str, ...],
        Field(description="监听的交易单元标识列表，至少选择一个交易单元"),
    ] = ()
    change_kind: Annotated[
        UnitRiskEventChangeKind,
        Field(description="收紧触发条件：mode_tightened 模式变严、cap_lowered 上限下调、any_tightening 任一收紧"),
    ] = "any_tightening"
    only_when_overweight: Annotated[
        bool,
        Field(description="是否仅在目标单元当前总仓位高于新上限时触发；缺持仓估值无法确认超仓时不触发"),
    ] = False


type EntrySchedule = Annotated[
    ManualSchedule
    | DailySchedule
    | IntervalSchedule
    | WatchlistEventSchedule
    | OrderEventSchedule
    | UnitRiskEventSchedule,
    Field(discriminator="mode"),
]


def is_event_schedule(schedule: EntrySchedule) -> bool:
    """
    判断入口调度是否属于事件驱动模式（股票池变化、委托事件或单元风控变化）。
    """
    return isinstance(schedule, (WatchlistEventSchedule, OrderEventSchedule, UnitRiskEventSchedule))


@dataclass(frozen=True)
class TriggerNode:
    """
    配置启动条件的入口，节点身份跨修订保持。
    """

    kind: Annotated[Literal["trigger"], Field(description="入口节点类型标记")]
    name: Annotated[str, Field(description="画布显示的入口名称")]
    schedule: Annotated[EntrySchedule, Field(description="入口独立调度规则")]
    run_seconds: Annotated[int, Field(gt=0, strict=True, description="从实际接纳起算的最长轮次秒数")] = 300
    result_seconds: Annotated[int, Field(gt=0, strict=True, description="从实时证据采集时点起算的有效秒数")] = 60
    plan_seconds: Annotated[
        int, Field(gt=0, strict=True, description="从计划生成起算的有效秒数，受更早的输入和轮次截止限制")
    ] = 60


@dataclass(frozen=True)
class SourceNode:
    """
    选择外部策略；发布、计批及轮询规则由选股来源管理。
    """

    kind: Annotated[Literal["source"], Field(description="选股来源节点类型标记")]
    plugin_id: Annotated[str, Field(description="提供该策略的选股来源插件标识")]
    strategy_id: Annotated[str, Field(description="外部策略标识")]


@dataclass(frozen=True)
class PositionsNode:
    """
    读取所选单元的持仓，按市场和代码汇聚并保留各单元归属。
    """

    kind: Annotated[Literal["positions"], Field(description="持仓来源节点类型标记")]
    unit_ids: tuple[str, ...]


type OrderScope = Literal["current_workflow", "unit_managed"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class OpenOrdersNode:
    """
    读取指定交易单元当前未终结的在途委托；即使股票已离池或尚无成交也能找到原单，并保留原单明细与归属单元。
    """

    kind: Annotated[Literal["open_orders"], Field(description="在途委托来源节点类型标记")]
    unit_ids: Annotated[tuple[str, ...], Field(description="待读取在途委托的交易单元标识列表")] = ()
    side: Annotated[Side | None, Field(description="可选买卖方向筛选；为空表示双向全部")] = None
    scope: Annotated[
        OrderScope,
        Field(
            description="委托归属范围：current_workflow（仅本工作流，默认）或 unit_managed（指定单元内工作台管理的全部委托）"
        ),
    ] = "current_workflow"


@dataclass(frozen=True)
class SecuritiesNode:
    """
    手动指定的普通 A 股集合，按市场和代码确定身份。
    """

    kind: Annotated[Literal["securities"], Field(description="指定证券节点类型标记")]
    securities: Annotated[tuple[Security, ...], Field(description="手动指定的普通 A 股列表")]


@dataclass(frozen=True)
class WatchlistNode:
    """
    读取具名股票池的当前有效成员及其冻结入池快照；当日池按北京时间自然日隔离。
    """

    kind: Annotated[Literal["watchlist"], Field(description="股票池读取节点类型标记")]
    watchlist_id: Annotated[str, Field(description="目标股票池稳定标识")]


@dataclass(frozen=True)
class WatchlistWriteNode:
    """
    将上游股票集合写入具名股票池；添加与移除仅处理归属明确成员，覆盖遇未知归属或上游失败时保留原池。
    """

    kind: Annotated[Literal["watchlist_write"], Field(description="股票池写入节点类型标记")]
    watchlist_id: Annotated[str, Field(description="目标股票池稳定标识")]
    operation: Annotated[
        WatchlistWriteOperation, Field(description="写入方式：add 添加、replace 覆盖、remove 移除")
    ] = "add"
    update_existing: Annotated[bool, Field(description="仅 add 生效：成员已存在时是否刷新其入池快照")] = False
    capture_fields: Annotated[
        tuple[str, ...],
        Field(description="可选的显式捕获计算字段名列表；为空时自动保存上游全部命名计算字段"),
    ] = ()


type UnitScope = Literal["current", "fixed"]
ConstantOperand = ConstantValue
FormulaOperand = FormulaOutputValue
FieldOperand = FieldRefValue
NumericOperand = ValueSpec

__all_reexports__ = (
    CompareCondition,
    Comparison,
    Condition,
    ConditionGroup,
    ConditionNode,
    SetStatKind,
    SetStatSummary,
    SetStatValue,
    iter_conditions,
    iter_value_spec_uses,
)

ROUTE_OTHER_PORT_ID = "other"
ROUTE_INCOMPUTABLE_PORT_ID = "incomputable"
ROUTE_RESERVED_PORT_IDS: frozenset[str] = frozenset({"in", "start", ROUTE_OTHER_PORT_ID, ROUTE_INCOMPUTABLE_PORT_ID})
ROUTE_RESERVED_RULE_NAMES: tuple[str, ...] = ("其他", "不可计算")


type ConfirmationMode = Literal["immediate", "consecutive_count", "duration_seconds"]
type PassMode = Literal["every_match", "first_match", "rising_edge"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ConfirmationRule:
    """
    单条条件分流规则的确认要求：立即确认、连续满足指定次数或持续满足指定秒数。
    """

    mode: Annotated[ConfirmationMode, Field(description="确认方式：立即、连续满足次数或持续满足秒数")] = "immediate"
    count: Annotated[int, Field(description="连续满足次数；仅 mode 为 consecutive_count 时生效，须 ≥ 1")] = 1
    seconds: Annotated[int, Field(description="持续满足秒数；仅 mode 为 duration_seconds 时生效，须 > 0")] = 0


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class RouteRule:
    """
    条件分流中的单条普通规则；port_id 在节点内承担稳定输出端口身份，不随名称、位置或优先级变化。
    """

    port_id: Annotated[str, Field(description="本规则对应的稳定输出端口身份")]
    name: Annotated[str, Field(description="面向用户的规则展示名称，不承担端口身份")]
    condition: Annotated[ConditionGroup, Field(description="本规则的根条件组，支持嵌套全部或任一子条件组")]
    custom_name: Annotated[bool, Field(description="是否为手动自定义名称；为 True 时不随条件变更自动重写")] = False
    confirmation: Annotated[ConfirmationRule, Field(description="确认要求，默认立即确认")] = field(
        default_factory=ConfirmationRule
    )
    pass_mode: Annotated[PassMode, Field(description="确认后的放行方式，默认每次满足均放行")] = "every_match"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class RouteNode:
    """
    逐成员按互斥或独立模式判断普通规则，全部明确不满足才进入固定兜底出口「其他」。
    保留输入来源、相对顺序、原排序依据、判断证据与持仓上下文。
    """

    kind: Annotated[Literal["route"], Field(description="条件分流节点类型标记")]
    rules: Annotated[tuple[RouteRule, ...], Field(description="普通规则，至少一条，顺序仅在互斥匹配时决定优先级")]
    match_mode: Annotated[
        Literal["exclusive", "independent"],
        Field(description="匹配模式：互斥匹配遇首个命中或不可计算即停止，独立匹配分别判断所有规则"),
    ] = "exclusive"
    show_other: Annotated[
        bool,
        Field(description="是否在画布显示兜底「其他」出口；仅影响画布显隐，不改变分流归属，已连接时不可隐藏"),
    ] = False
    show_incomputable: Annotated[
        bool,
        Field(description="是否在画布上展开独立的「不可计算」输出端口；隐藏不改变判断与结果发布，已连接时不得隐藏"),
    ] = False
    unit_ids: Annotated[
        tuple[str, ...],
        Field(description="可选显式指定的交易单元列表，用于在普通股票集合上按各单元持仓或空仓分别判断"),
    ] = ()
    flow_mode: Annotated[
        FlowMode,
        Field(description="节点运行模式：stocks 逐股分流（默认），control 无股票输入的纯控制流门控"),
    ] = "stocks"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ComputedField:
    """
    计算节点中按顺序定义的单个命名计算字段；可引用上游字段或本节点先前已定义的字段。
    """

    name: Annotated[str, Field(min_length=1, description="本节点内唯一的命名字段名称")]
    value: Annotated[ValueSpec, Field(description="字段计算来源：常量、字段引用、内联表达式或公式输出")]
    unit: Annotated[ValueUnit, Field(description="展示单位提示，不改变底层数值口径")] = "number"
    kind: Annotated[Literal["field"], Field(description="单字段计算项类型标记")] = "field"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ComputedFormulaOutputs:
    """
    在计算节点中一次绑定公式并导出其多个命名输出；共享同一组参数、行情口径与计算时点。
    """

    use: Annotated[FormulaUse, Field(description="公式引用（含选定的多个输出、参数绑定、行情口径与可选基准证券）")]
    aliases: Annotated[
        dict[str, str],
        Field(description="可选的输出重命名映射（原输出名 -> 自定义字段名）；未指定时沿用原输出名"),
    ] = field(default_factory=dict)
    fallback: Annotated[
        ValueSpec | None,
        Field(description="单股输入缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Annotated[Literal["formula_outputs"], Field(description="多输出公式计算项类型标记")] = "formula_outputs"


type ComputeFieldSpec = Annotated[
    ComputedField | ComputedFormulaOutputs,
    Field(discriminator="kind"),
]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ComputeNode:
    """
    顺序计算节点；依次定义多个命名字段或绑定多输出公式，固定计算时点与输入范围并随成员向下游传递。
    """

    kind: Annotated[Literal["compute"], Field(description="计算节点类型标记")]
    fields: Annotated[
        tuple[ComputeFieldSpec, ...],
        Field(description="按顺序求值的命名字段与多输出公式列表，至少一项"),
    ]
    flow_mode: Annotated[
        FlowMode,
        Field(description="节点运行模式：stocks 处理股票集合（默认），control 无股票输入的纯控制流"),
    ] = "stocks"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class SetNode:
    """
    集合运算；差集通过显式 minuend（被减数）与 subtrahend（减数）输入端口区分角色，连接次序不改变语义。
    """

    kind: Annotated[Literal["set"], Field(description="集合运算节点类型标记")]
    operation: Annotated[Literal["union", "intersection", "difference"], Field(description="并集、交集或差集")]


@dataclass(frozen=True)
class SortTerm:
    """
    排序依据（统一 ValueSpec）、方向和非负权重；权重为零不触发计算。
    """

    value: Annotated[ValueSpec, Field(description="排序依据（字段、内联表达式、计算结果或公式输出）")]
    direction: Literal["ascending", "descending"] = "descending"
    weight: float = 1.0


@dataclass(frozen=True)
class SortNode:
    """
    单项、同值再比（逐条件）或当前完整集合归一化加权排序；可选内联截取前 N 只。
    """

    kind: Annotated[Literal["sort"], Field(description="排序节点类型标记")]
    method: Literal["single", "lexicographic", "weighted"]
    terms: tuple[SortTerm, ...]
    top_n: Annotated[
        int | None,
        Field(description="可选内联截取前 N 只；为空表示保留全部有序成员，等效于排序后立即接截取节点"),
    ] = None


@dataclass(frozen=True)
class TakeNode:
    """
    按当前顺序取前 count 项。
    """

    kind: Annotated[Literal["take"], Field(description="截取节点类型标记")]
    count: int


type PricingMode = Literal[
    "counterparty",
    "same_side",
    "bid",
    "ask",
    "last",
    "fixed",
    "previous_close",
    "open",
    "upper_limit",
    "lower_limit",
    "field",
    "formula",
]
type PricingOffsetMode = Literal["none", "amount", "pct"]
type PricingSourceKind = Literal["realtime", "frozen"]


@dataclass(frozen=True)
class Pricing:
    """
    委托限价规则。支持对手方、同侧、买卖一至五档、最新价、固定价、有效昨收、开盘价、涨跌停价、字段及公式；
    支持按金额（元）或比例（如 0.02 表示 +2%）偏移，按 0.01 元价格单位四舍五入后再校验涨跌停边界。
    """

    mode: Annotated[PricingMode, Field(description="定价方式")]
    rank: Annotated[
        int | None,
        Field(description="盘口档位 1 至 5；仅 bid、ask、counterparty、same_side 可用，对手/同侧为空时默认 1 档"),
    ] = None
    price: Annotated[Decimal | None, Field(description="固定限价（元）；仅 mode 为 fixed 时使用")] = None
    value: Annotated[
        ValueSpec | None,
        Field(description="动态定价依据；mode 为 field 时为字段引用，mode 为 formula 时为公式输出或表达式"),
    ] = None
    offset_mode: Annotated[
        PricingOffsetMode,
        Field(description="价格偏移方式：none（不偏移）、amount（按元偏移）、pct（按比例偏移，0.02 表示 +2%）"),
    ] = "none"
    offset_value: Annotated[
        Decimal,
        Field(description="价格偏移量；none 时为 0，amount 单位元，pct 为比例（须大于 -1）"),
    ] = Decimal(0)


type TradeAction = Literal["buy", "sell", "rebalance"]
type TradeUnitScope = Literal["inherit", "fixed"]
type BuySizingMode = Literal[
    "fixed_shares",
    "fixed_amount",
    "total_assets_pct",
    "equal_batch",
]
type SellSizingMode = Literal[
    "all",
    "fixed_shares",
    "fixed_amount",
    "position_pct",
    "sellable_pct",
]
type RebalanceSizingMode = Literal[
    "target_shares",
    "target_value",
    "target_weight_pct",
    "equal_weight_batch",
]
type TradeSizingMode = BuySizingMode | SellSizingMode | RebalanceSizingMode
type RebalanceDirection = Literal["both", "buy_only", "sell_only"]
type MinDeltaUnit = Literal["shares", "amount", "weight_pct"]
type ShortagePolicy = Literal["best_effort", "skip"]

BUY_SIZING_MODES: tuple[BuySizingMode, ...] = (
    "fixed_shares",
    "fixed_amount",
    "total_assets_pct",
    "equal_batch",
)
SELL_SIZING_MODES: tuple[SellSizingMode, ...] = (
    "all",
    "fixed_shares",
    "fixed_amount",
    "position_pct",
    "sellable_pct",
)
REBALANCE_SIZING_MODES: tuple[RebalanceSizingMode, ...] = (
    "target_shares",
    "target_value",
    "target_weight_pct",
    "equal_weight_batch",
)
BOOK_PRICING_MODES: frozenset[PricingMode] = frozenset({"bid", "ask", "counterparty", "same_side"})


def trade_rules_catalog() -> dict[str, list[str]]:
    """
    导出交易数量模式白名单、盘口定价模式集合及分流保留端口/名称，供前端共享单一事实来源。
    """
    return {
        "buy_sizing_modes": list(BUY_SIZING_MODES),
        "sell_sizing_modes": list(SELL_SIZING_MODES),
        "rebalance_sizing_modes": list(REBALANCE_SIZING_MODES),
        "book_pricing_modes": ["counterparty", "same_side", "bid", "ask"],
        "route_reserved_port_ids": sorted(ROUTE_RESERVED_PORT_IDS),
        "route_reserved_rule_names": list(ROUTE_RESERVED_RULE_NAMES),
    }


def default_trade_pricing(action: TradeAction) -> Pricing:
    """
    返回指定交易操作的默认定价规则；调仓默认对手一档，买入与卖出默认有效昨收。
    """
    if action == "rebalance":
        return Pricing("counterparty", rank=1)
    return Pricing("previous_close")


@dataclass(frozen=True)
class TradeSizing:
    """
    交易节点的数量与资金分配表达；支持固定值、可用字段、内联表达式与公式输出。
    百分比统一以比例口径存储（如 0.2 表示 20%），金额单位为元，股数单位为股。
    """

    mode: Annotated[
        TradeSizingMode,
        Field(
            description=(
                "数量方式：买入支持 fixed_shares/fixed_amount/total_assets_pct/equal_batch；"
                "卖出支持 all/fixed_shares/fixed_amount/position_pct/sellable_pct；"
                "调仓支持 target_shares/target_value/target_weight_pct/equal_weight_batch"
            )
        ),
    ]
    value: Annotated[
        ValueSpec | None,
        Field(description="数量、金额或比例值来源（固定值、字段、表达式或公式输出）；all 为空"),
    ] = None
    direction: Annotated[
        RebalanceDirection,
        Field(description="调仓方向：both（双向，默认）、buy_only（仅买入）、sell_only（仅卖出）"),
    ] = "both"
    min_delta: Annotated[
        ValueSpec | None,
        Field(description="调仓最小调整差额阈值；为空表示关闭，达到阈值（含等号）后按完整差额规划"),
    ] = None
    min_delta_unit: Annotated[
        MinDeltaUnit,
        Field(description="调仓最小调整差额单位：shares（股）、amount（元）、weight_pct（仓位比例，如 0.01 表示 1%）"),
    ] = "amount"


def default_trade_sizing(action: TradeAction, mode: TradeSizingMode | None = None) -> TradeSizing:
    """
    返回指定交易操作及数量方式的规范默认 TradeSizing 模板，供后端目录与前端编辑器共享单一事实来源。
    """
    resolved: TradeSizingMode
    if mode is None:
        resolved = "fixed_shares" if action == "buy" else "all" if action == "sell" else "target_weight_pct"
    else:
        resolved = mode
    if resolved == "all":
        return TradeSizing("all")
    if resolved == "fixed_shares":
        return TradeSizing("fixed_shares", value=ConstantValue(100.0, "shares"))
    if resolved == "fixed_amount":
        return TradeSizing("fixed_amount", value=ConstantValue(10000.0, "yuan"))
    if resolved == "total_assets_pct":
        return TradeSizing("total_assets_pct", value=ConstantValue(0.1, "percent"))
    if resolved == "equal_batch":
        return TradeSizing("equal_batch", value=ConstantValue(1.0, "percent"))
    if resolved == "position_pct":
        return TradeSizing("position_pct", value=ConstantValue(0.5, "percent"))
    if resolved == "sellable_pct":
        return TradeSizing("sellable_pct", value=ConstantValue(1.0, "percent"))
    if resolved == "target_shares":
        return TradeSizing("target_shares", value=ConstantValue(100.0, "shares"))
    if resolved == "target_value":
        return TradeSizing("target_value", value=ConstantValue(10000.0, "yuan"))
    if resolved == "equal_weight_batch":
        return TradeSizing("equal_weight_batch", value=ConstantValue(1.0, "percent"))
    return TradeSizing("target_weight_pct", value=ConstantValue(0.1, "percent"))


def default_pricing_for_mode(mode: PricingMode) -> Pricing:
    """
    返回指定定价方式的默认 Pricing 模板，供前后端共享。
    """
    if mode in BOOK_PRICING_MODES:
        return Pricing(mode, rank=1)
    if mode == "fixed":
        return Pricing("fixed", price=Decimal("10.00"))
    if mode == "field":
        return Pricing("field", value=FieldRefValue("market", "last"))
    if mode == "formula":
        from .data import InputSpec

        return Pricing(
            "formula",
            value=FormulaOutputValue(FormulaUse("", (), {}, InputSpec("day", "none", False, 120)), None),
        )
    return Pricing(mode)


def default_schedule_for_mode(
    mode: Literal["manual", "daily", "interval", "watchlist_event", "order_event", "unit_risk_event"],
) -> EntrySchedule:
    """
    返回指定触发调度模式的默认 EntrySchedule 模板。
    """
    if mode == "manual":
        return ManualSchedule("manual")
    if mode == "daily":
        return DailySchedule("daily", ("09:26:00",))
    if mode == "interval":
        return IntervalSchedule("interval", 60, (ScheduleWindow("09:30:00", "11:30:00"),))
    if mode == "watchlist_event":
        return WatchlistEventSchedule("watchlist_event", "", "joined")
    if mode == "unit_risk_event":
        return UnitRiskEventSchedule("unit_risk_event", ())
    return OrderEventSchedule("order_event", "each_fill")


def default_trade_node(action: TradeAction = "buy") -> TradeNode:
    """
    构造指定交易操作的规范默认 TradeNode。
    """
    return TradeNode(
        "trade",
        action,
        "fixed" if action == "buy" else "inherit",
        (),
        default_trade_sizing(action),
        TradeRule(0, default_trade_pricing(action)),
    )


@dataclass(frozen=True)
class TradeRule:
    """
    交易执行规则。priority 数字越小优先级越高，默认 0（同级对称裁决）。
    """

    priority: Annotated[int, Field(description="仲裁优先级，数字越小优先级越高，默认 0（同级）")] = 0
    pricing: Pricing = Pricing("previous_close")
    confirmation: Literal["manual", "auto"] = "manual"
    shortage_policy: Annotated[
        ShortagePolicy,
        Field(description="资金或可卖量不足时的处理方式：best_effort（尽量执行）或 skip（整笔跳过）"),
    ] = "best_effort"
    opening_auction: bool = False
    closing_auction: bool = False
    pre_submit: bool = False


@dataclass(frozen=True)
class TradeNode:
    """
    统一交易节点；支持买入、卖出与调仓三种操作，可原地切换并保留连线。
    unit_scope 为 fixed 时使用 unit_ids 指定的交易单元；为 inherit 时沿用上游成员携带的单元归属。
    """

    kind: Annotated[Literal["trade"], Field(description="交易意图节点类型标记")]
    action: Annotated[TradeAction, Field(description="交易操作：buy（买入）、sell（卖出）、rebalance（调仓）")]
    unit_scope: Annotated[
        TradeUnitScope,
        Field(description="交易单元范围：fixed（指定单元）或 inherit（沿用输入归属）"),
    ] = "fixed"
    unit_ids: Annotated[
        tuple[str, ...],
        Field(description="unit_scope 为 fixed 时待独立规划的交易单元标识列表，支持实盘与虚拟混选"),
    ] = ()
    sizing: Annotated[TradeSizing, Field(description="交易数量设置")] = TradeSizing(
        "fixed_shares", value=ConstantValue(100.0, "shares")
    )
    rule: Annotated[
        TradeRule,
        Field(description="交易委托规则：含优先级、报价方式、确认方式及集合竞价与预提交开关"),
    ] = TradeRule()
    max_buy_count: Annotated[
        int | None,
        Field(description="本次最多买入证券数（仅买入生效）；为空表示不限，规划阶段按原输入顺序递补"),
    ] = None


type CancelUnitScope = Literal["inherit", "fixed"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CancelNode:
    """
    按输入股票、交易单元、方向与工作流范围筛选在途委托并发起撤单；目标环境交易许可关闭时仅预览而不请求终端撤单。
    """

    kind: Annotated[Literal["cancel"], Field(description="撤单意图节点类型标记")]
    unit_scope: Annotated[
        CancelUnitScope,
        Field(description="交易单元范围：inherit（沿用输入归属，默认）或 fixed（指定单元）"),
    ] = "inherit"
    unit_ids: Annotated[
        tuple[str, ...],
        Field(description="unit_scope 为 fixed 时待撤单的交易单元标识列表"),
    ] = ()
    side: Annotated[Side | None, Field(description="可选买卖方向筛选；为空表示双向全部")] = None
    scope: Annotated[
        OrderScope,
        Field(
            description="撤单归属范围：current_workflow（仅本工作流，默认）或 unit_managed（指定单元内工作台管理的全部委托）"
        ),
    ] = "current_workflow"


type UnitRiskOutcome = Literal["applied", "preview", "locked", "skipped", "error"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnitRiskNode:
    """
    单元控仓动作节点；按触发入口（workflow_id + entry_id）写入目标交易单元风控约束。
    同入口单轮并行激活多路写同一单元时先取严合成再整体替换该入口此前约束；不同入口各自保留并取最严生效。
    """

    kind: Annotated[Literal["unit_risk"], Field(description="单元控仓动作节点类型标记")]
    unit_ids: Annotated[tuple[str, ...], Field(description="目标交易单元标识列表，至少选择一个")] = ()
    trading_mode: Annotated[
        TradingMode,
        Field(description="目标交易模式：allow_all 允许买卖、reduce_only 只减不增、paused 暂停委托"),
    ] = "allow_all"
    total_position_pct: Annotated[
        ValueSpec | None,
        Field(description="可选总仓位上限（0 < pct <= 1，支持固定值、字段、表达式或公式输出）；为空表示不额外收紧上限"),
    ] = None
    validity: Annotated[
        RiskConstraintValidity,
        Field(description="约束有效期：trading_day 仅当日有效（默认），permanent 持续有效"),
    ] = "trading_day"
    label: Annotated[str, Field(description="可选约束备注标签，便于在单元管理页追溯来源")] = ""


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnitRiskAction:
    """
    单元控仓节点针对单个目标交易单元产生的执行或预览记录。
    """

    node_id: Annotated[str, Field(description="来源单元控仓节点标识")]
    unit_id: Annotated[str, Field(description="目标交易单元标识")]
    environment: Annotated[TradingEnvironment, Field(description="目标交易单元环境：live 或 simulated")]
    outcome: Annotated[
        UnitRiskOutcome,
        Field(
            description="处理结果：applied 已生效、preview 仅预览未落盘、locked 当日人工锁定未覆盖、skipped 跳过、error 求值失败保留原约束"
        ),
    ]
    trading_mode: Annotated[TradingMode, Field(description="拟写入或合并后的交易模式")]
    total_position_pct: Annotated[
        Decimal | None,
        Field(description="拟写入或合并后的总仓位上限（0 < pct <= 1）；为空表示不额外收紧上限"),
    ] = None
    validity: Annotated[RiskConstraintValidity, Field(description="拟写入或合并后的约束有效期")] = "trading_day"
    previous_effective_mode: Annotated[TradingMode | None, Field(description="执行前的单元生效交易模式")] = None
    previous_effective_cap: Annotated[Decimal | None, Field(description="执行前的单元生效总仓位上限")] = None
    effective_trading_mode: Annotated[TradingMode | None, Field(description="写入或预计合成后的生效交易模式")] = None
    effective_total_position_pct: Annotated[Decimal | None, Field(description="写入或预计合成后的生效总仓位上限")] = (
        None
    )
    authorized: Annotated[bool, Field(description="目标环境交易许可是否开启")] = False
    reason: Annotated[str | None, Field(description="预览、锁定、跳过或失败原因说明")] = None
    label: Annotated[str, Field(description="约束备注标签")] = ""


type NodeConfig = (
    TriggerNode
    | SourceNode
    | WatchlistNode
    | PositionsNode
    | OpenOrdersNode
    | SecuritiesNode
    | ComputeNode
    | RouteNode
    | SetNode
    | SortNode
    | TakeNode
    | WatchlistWriteNode
    | TradeNode
    | CancelNode
    | UnitRiskNode
)

_STOCKS_DATA_TYPES: tuple[PortDataType, ...] = ("stocks",)


def node_ports(config: NodeConfig) -> tuple[PortDescriptor, ...]:
    """
    返回指定节点配置声明的全部输入与输出端口。
    固定端口与后续动态端口共用同一 PortDescriptor 契约，端口在节点内以 port_id 唯一标识。

    :param config: 节点配置对象。
    :return: 按输入在前、输出在后的稳定声明顺序返回的端口元组。
    """
    if isinstance(config, TriggerNode):
        if is_event_schedule(config.schedule):
            return (
                PortDescriptor("out", "out", "data", "事件股票", _STOCKS_DATA_TYPES, min_edges=0, max_edges=None),
                PortDescriptor("start", "out", "start", "启动", (), min_edges=0, max_edges=None),
            )
        return (PortDescriptor("start", "out", "start", "启动", (), min_edges=1, max_edges=None),)
    if isinstance(config, (SourceNode, WatchlistNode, PositionsNode, OpenOrdersNode, SecuritiesNode)):
        return (
            PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
            PortDescriptor("out", "out", "data", "股票集合", _STOCKS_DATA_TYPES, min_edges=0, max_edges=None),
        )
    if isinstance(config, SetNode):
        if config.operation == "difference":
            return (
                PortDescriptor("minuend", "in", "data", "保留名单", _STOCKS_DATA_TYPES, min_edges=1, max_edges=1),
                PortDescriptor("subtrahend", "in", "data", "排除名单", _STOCKS_DATA_TYPES, min_edges=1, max_edges=None),
                PortDescriptor("out", "out", "data", "输出", _STOCKS_DATA_TYPES, min_edges=0, max_edges=None),
            )
        return (
            PortDescriptor("in", "in", "data", "输入", _STOCKS_DATA_TYPES, min_edges=2, max_edges=None),
            PortDescriptor("out", "out", "data", "输出", _STOCKS_DATA_TYPES, min_edges=0, max_edges=None),
        )
    if isinstance(config, RouteNode):
        if config.flow_mode == "control":
            return (
                PortDescriptor("start", "in", "start", "启动", (), min_edges=1, max_edges=None),
                *(
                    PortDescriptor(
                        rule.port_id,
                        "out",
                        "start",
                        rule.name.strip() or f"规则 {idx}",
                        (),
                        min_edges=0,
                        max_edges=None,
                        dynamic=True,
                    )
                    for idx, rule in enumerate(config.rules, 1)
                ),
                PortDescriptor(
                    ROUTE_OTHER_PORT_ID,
                    "out",
                    "start",
                    "其他",
                    (),
                    min_edges=0,
                    max_edges=None,
                    dynamic=False,
                ),
                PortDescriptor(
                    ROUTE_INCOMPUTABLE_PORT_ID,
                    "out",
                    "start",
                    "不可计算",
                    (),
                    min_edges=0,
                    max_edges=None,
                    dynamic=False,
                ),
            )
        return (
            PortDescriptor("in", "in", "data", "输入", _STOCKS_DATA_TYPES, min_edges=1, max_edges=1),
            *(
                PortDescriptor(
                    rule.port_id,
                    "out",
                    "data",
                    rule.name.strip() or f"规则 {idx}",
                    _STOCKS_DATA_TYPES,
                    min_edges=0,
                    max_edges=None,
                    dynamic=True,
                )
                for idx, rule in enumerate(config.rules, 1)
            ),
            PortDescriptor(
                ROUTE_OTHER_PORT_ID,
                "out",
                "data",
                "其他",
                _STOCKS_DATA_TYPES,
                min_edges=0,
                max_edges=None,
                dynamic=False,
            ),
            PortDescriptor(
                ROUTE_INCOMPUTABLE_PORT_ID,
                "out",
                "data",
                "不可计算",
                _STOCKS_DATA_TYPES,
                min_edges=0,
                max_edges=None,
                dynamic=False,
            ),
        )
    if isinstance(config, ComputeNode):
        if config.flow_mode == "control":
            return (
                PortDescriptor("start", "in", "start", "启动", (), min_edges=1, max_edges=None),
                PortDescriptor("start", "out", "start", "启动", (), min_edges=0, max_edges=None),
            )
        return (
            PortDescriptor("in", "in", "data", "输入", _STOCKS_DATA_TYPES, min_edges=1, max_edges=1),
            PortDescriptor("out", "out", "data", "输出", _STOCKS_DATA_TYPES, min_edges=0, max_edges=None),
            PortDescriptor("start", "out", "start", "启动", (), min_edges=0, max_edges=None),
        )
    if isinstance(config, (SortNode, TakeNode)):
        return (
            PortDescriptor("in", "in", "data", "输入", _STOCKS_DATA_TYPES, min_edges=1, max_edges=1),
            PortDescriptor("out", "out", "data", "输出", _STOCKS_DATA_TYPES, min_edges=0, max_edges=None),
        )
    if isinstance(config, UnitRiskNode):
        return (PortDescriptor("start", "in", "start", "启动", (), min_edges=1, max_edges=None),)
    return (PortDescriptor("in", "in", "data", "股票输入", _STOCKS_DATA_TYPES, min_edges=1, max_edges=1),)


@dataclass(frozen=True)
class Node:
    """
    稳定节点标识、画布坐标、可选自定义显示名称及配置；坐标与显示名称不决定连线语义或优先级。
    """

    node_id: str
    x: float
    y: float
    enabled: bool
    config: NodeConfig
    name: Annotated[str, Field(description="自定义节点显示名称；为空时按节点类型或配置展示")] = ""


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Edge:
    """
    有向依赖边，两端均明确本图节点与稳定端口身份。
    """

    edge_id: Annotated[str, Field(description="连线稳定标识")]
    source_node_id: Annotated[str, Field(description="起点节点标识")]
    source_port_id: Annotated[str, Field(description="起点输出端口稳定身份")]
    target_node_id: Annotated[str, Field(description="终点节点标识")]
    target_port_id: Annotated[str, Field(description="终点输入端口稳定身份")]
    kind: Annotated[Literal["start", "data"], Field(description="启动连线或数据依赖")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Graph:
    """
    整图保存的节点与连接。启动和数据连接有各自的目标约束。
    """

    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]


type RouteDiagnosticKind = Literal["duplicate", "contradiction", "shadowed"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class GraphWarning:
    """
    工作流草稿的非阻断诊断警告；不阻止校验通过或保存，用于定位重复规则、简单区间矛盾与确定遮蔽。
    """

    kind: Annotated[
        RouteDiagnosticKind,
        Field(description="诊断类型：duplicate 重复规则、contradiction 简单区间矛盾、shadowed 确定遮蔽"),
    ]
    message: Annotated[str, Field(description="面向编排者的中文说明，明确指出受影响规则与原因")]
    node_id: Annotated[str, Field(description="所属条件分流节点标识")]
    port_id: Annotated[str, Field(description="受影响规则对应的稳定出口身份")]
    related_port_id: Annotated[
        str | None,
        Field(description="引起重复或遮蔽的先前规则出口身份；区间矛盾时为空"),
    ] = None


type WorkflowRunState = Literal["running", "partial", "paused"]


@dataclass(frozen=True)
class Workflow:
    """
    当前保存身份及控制状态；整图运行状态、实盘与模拟提交授权及入口计数均为入口状态汇总。
    """

    workflow_id: str
    name: str
    revision_id: str
    paused: Annotated[bool, Field(description="是否无运行中入口（全部入口暂停、无入口或已归档）；仅用于汇总")]
    live_authorized: Annotated[bool, Field(description="是否至少有一个入口且所有入口均允许实盘提交；仅用于汇总")]
    simulated_authorized: Annotated[bool, Field(description="是否至少有一个入口且所有入口均允许模拟提交；仅用于汇总")]
    archived: bool
    entry_count: Annotated[int, Field(description="当前修订的触发入口总数；仅用于汇总")] = 0
    live_authorized_entries: Annotated[int, Field(description="允许实盘提交的触发入口数；仅用于汇总")] = 0
    simulated_authorized_entries: Annotated[int, Field(description="允许模拟提交的触发入口数；仅用于汇总")] = 0
    running_entries: Annotated[int, Field(description="未暂停的触发入口数；仅用于汇总")] = 0
    run_state: Annotated[
        WorkflowRunState,
        Field(description="按入口汇总的运行状态：全部运行为 running，部分运行为 partial，全部暂停或无入口为 paused"),
    ] = "paused"
    has_draft: Annotated[bool, Field(description="是否存在尚未正式保存或放弃的工作流草稿；仅用于汇总")] = False


@dataclass(frozen=True)
class WorkflowDraft:
    """
    工作流未保存草稿；允许包含未完成节点与未接全连线，不参与正式调度与公式引用校验。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    base_revision_id: Annotated[str, Field(description="草稿对应的底稿修订标识")]
    draft_version: Annotated[int, Field(description="服务端已接受的单调草稿暂存序号")]
    updated_at: Annotated[datetime, Field(description="最近一次暂存时间")]
    graph: Annotated[Graph, Field(description="暂存中的完整画布草稿")]


@dataclass(frozen=True)
class WorkflowDraftState:
    """
    工作流草稿查询与放弃响应；无活动草稿时返回最新单调序号，供新编辑继续递增并防迟到暂存复活旧草稿。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    draft_version: Annotated[int, Field(description="服务端当前最高草稿序号（含放弃与保存清理推进）")]
    draft: Annotated[WorkflowDraft | None, Field(description="当前未保存草稿；无草稿时为空")] = None


@dataclass(frozen=True)
class Entry:
    """
    当前修订中一个触发入口的名称及运行控制；实盘与模拟提交授权相互独立。
    """

    entry_id: Annotated[str, Field(description="跨修订保持的触发节点身份")]
    name: Annotated[str, Field(description="入口名称")]
    paused: Annotated[bool, Field(description="是否暂停接纳新轮")]
    live_authorized: Annotated[bool, Field(description="是否允许新轮提交实盘委托")]
    simulated_authorized: Annotated[bool, Field(description="是否允许新轮提交模拟委托")]


@dataclass(frozen=True)
class ScheduleSkip:
    """
    实际检查过的预定时刻及未接纳原因。
    """

    revision_id: Annotated[str, Field(description="检查时的工作流修订")]
    scheduled_at: Annotated[datetime, Field(description="发生跳过的北京时间格点")]
    checked_at: Annotated[datetime, Field(description="实际检查时间")]
    reason: Annotated[
        Literal["busy", "calendar_unknown", "check_elapsed"],
        Field(description="入口忙、交易日未知或检查时已跨过预定整秒"),
    ]
    current_run_id: Annotated[str | None, Field(description="当时占用入口的轮次")]


type EntryEventStatus = Literal["queued", "dispatched", "deduped", "expired", "loop_blocked"]
type EntryEventKind = Literal["watchlist_event", "order_event", "unit_risk_event"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistEventFacts:
    """
    股票池成员真实加入或移出事件在写入时固定下来的批次事实，后续排队派发时保持不变。
    """

    watchlist_id: Annotated[str, Field(description="股票池稳定标识")]
    watchlist_name: Annotated[str, Field(description="股票池名称")]
    change: Annotated[WatchlistEventChange, Field(description="变化方向：joined 真实加入，removed 真实移出")]
    operation: Annotated[WatchlistWriteOperation, Field(description="产生该变化的写入方式：add、replace 或 remove")]
    event_time: Annotated[datetime, Field(description="本次写入生效的原始时刻")]
    members: Annotated[tuple[WatchlistMember, ...], Field(description="本批真实加入或移出的冻结成员快照")] = ()
    source_workflow_id: Annotated[str | None, Field(description="发起写入的工作流标识；手工维护时为空")] = None
    source_entry_id: Annotated[str | None, Field(description="发起写入的入口标识；手工维护时为空")] = None
    source_node_id: Annotated[str | None, Field(description="发起写入的节点标识；手工维护时为空")] = None
    source_run_id: Annotated[str | None, Field(description="发起写入的轮次标识；手工维护时为空")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class OrderEventFacts:
    """
    委托成交或终结事件发生时固定下来的原单与成交事实；零成交终结时成交均价为空（不可计算）。
    """

    event_kind: Annotated[OrderEventKind, Field(description="触发本次事件的委托事件类型")]
    order_id: Annotated[str, Field(description="工作台原单稳定身份")]
    plan_id: Annotated[str, Field(description="来源固定计划身份")]
    source_workflow_id: Annotated[str, Field(description="发起该委托的工作流标识")]
    source_node_id: Annotated[str, Field(description="发起该委托的主交易节点标识")]
    unit_id: Annotated[str, Field(description="委托所属交易单元标识")]
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境")]
    side: Annotated[Side, Field(description="委托买卖方向")]
    security: Annotated[Security, Field(description="委托标的证券")]
    event_time: Annotated[datetime, Field(description="事件发生的原始时刻")]
    source_node_ids: Annotated[tuple[str, ...], Field(description="参与合并该计划的全部交易节点标识")] = ()
    termination: Annotated[str | None, Field(description="终结事件对应的终结类型；逐笔成交时为空")] = None
    fill_id: Annotated[str | None, Field(description="逐笔或首次成交对应的成交稳定身份；终结事件为空")] = None
    fill_price: Annotated[Decimal | None, Field(description="本笔成交价格（元/股）；终结事件为空")] = None
    fill_shares: Annotated[int | None, Field(description="本笔成交股数；终结事件为空")] = None
    fill_amount: Annotated[Decimal | None, Field(description="本笔成交金额（元）；终结事件为空")] = None
    cumulative_filled_shares: Annotated[int | None, Field(description="原单累计成交股数")] = None
    cumulative_filled_amount: Annotated[Decimal | None, Field(description="原单累计成交金额（元）")] = None
    average_fill_price: Annotated[
        Decimal | None,
        Field(description="原单累计成交均价（元/股）；零成交时为空（不可计算）"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnitRiskEventFacts:
    """
    交易单元最终生效风控状态收紧时固定下来的变化与超仓事实。
    交易模式在表达式与条件比较中以严格度数值编码（allow_all=0、reduce_only=1、paused=2），
    仓位比例为 0..1 小数口径，超仓金额单位为元。
    """

    unit_id: Annotated[str, Field(description="发生风控收紧的目标交易单元标识")]
    change_kind: Annotated[
        UnitRiskEventChangeKind,
        Field(description="本次收紧类型：mode_tightened 仅模式变严、cap_lowered 仅上限下调、any_tightening 同时收紧"),
    ]
    previous_trading_mode: Annotated[TradingMode, Field(description="变化前生效交易模式")]
    new_trading_mode: Annotated[TradingMode, Field(description="变化后生效交易模式")]
    previous_total_position_pct: Annotated[Decimal, Field(description="变化前生效总仓位上限（0..1 比例口径）")]
    new_total_position_pct: Annotated[Decimal, Field(description="变化后生效总仓位上限（0..1 比例口径）")]
    event_time: Annotated[datetime, Field(description="风控状态收紧生效的原始时刻")]
    current_total_position_pct: Annotated[
        Decimal | None,
        Field(description="当前总仓位（持仓市值 / 单元总资产，0..1 比例口径）；缺估值或总资产非正时为空"),
    ] = None
    overweight_pct: Annotated[
        Decimal | None,
        Field(description="超仓比例（max(0, 当前总仓位 - 新上限)，0..1 比例口径）；当前总仓位不可计算时为空"),
    ] = None
    overweight_amount: Annotated[
        Decimal | None,
        Field(description="超仓金额（max(0, 持仓市值 - 单元总资产 * 新上限)，元）；缺估值或总资产非正时为空"),
    ] = None
    source_workflow_id: Annotated[str | None, Field(description="引发变更的工作流标识；人工或配置变更时为空")] = None
    source_entry_id: Annotated[str | None, Field(description="引发变更的入口标识；人工或配置变更时为空")] = None
    source_run_id: Annotated[str | None, Field(description="引发变更的轮次标识；人工或配置变更时为空")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class EntryEvent:
    """
    事件入口的排队、派发、去重、过期与防循环记录，供运行视图追溯与异常高频联动排查。
    """

    event_id: Annotated[str, Field(description="入口内去重使用的稳定事件身份")]
    workflow_id: Annotated[str, Field(description="目标工作流标识")]
    entry_id: Annotated[str, Field(description="目标事件入口标识")]
    event_type: Annotated[
        EntryEventKind, Field(description="事件大类：watchlist_event、order_event 或 unit_risk_event")
    ]
    status: Annotated[
        EntryEventStatus,
        Field(
            description="事件处理状态：queued 排队中、dispatched 已派发、deduped 已去重、expired 已过期、loop_blocked 防循环阻断"
        ),
    ]
    chain_id: Annotated[str, Field(description="派生链稳定标识")]
    event_time: Annotated[datetime, Field(description="原始事件发生时刻")]
    created_at: Annotated[datetime, Field(description="事件入队或记录时刻")]
    chain_path: Annotated[tuple[str, ...], Field(description="派生链经过的来源与事件入口路径")] = ()
    expires_at: Annotated[datetime | None, Field(description="事件排队过期截止时刻")] = None
    updated_at: Annotated[datetime | None, Field(description="最近状态变更时刻")] = None
    run_id: Annotated[str | None, Field(description="派发启动的轮次标识；未派发时为空")] = None
    reason: Annotated[str | None, Field(description="去重、过期、暂停、重启或防循环阻断的原因说明")] = None
    dedup_count: Annotated[int, Field(ge=0, description="相同稳定事件身份被去重忽略的重复送达次数")] = 0
    securities: Annotated[tuple[Security, ...], Field(description="本次事件携带的相关证券列表")] = ()
    watchlist_event: Annotated[WatchlistEventFacts | None, Field(description="股票池事件原始事实")] = None
    order_event: Annotated[OrderEventFacts | None, Field(description="委托事件原始事实")] = None
    unit_risk_event: Annotated[UnitRiskEventFacts | None, Field(description="单元风控变化事件原始事实")] = None


@dataclass(frozen=True)
class EntryOverview(Entry):
    """
    当前修订的调度规则和严格晚于查询时刻的下次预定时间。
    """

    schedule: Annotated[EntrySchedule, Field(description="入口独立调度规则")]
    next_scheduled_at: Annotated[datetime | None, Field(description="下次可自动启动的北京时间，暂停或无法确定时为空")]
    schedule_problem: Annotated[str | None, Field(description="无法确定下次时间的原因")]
    current_run_id: Annotated[str | None, Field(description="当前活动轮次")]
    latest_skip: Annotated[ScheduleSkip | None, Field(description="最近一次实际检查到的跳过证据")]
    skip_count: Annotated[int, Field(description="实际记录的跳过总数")]
    queued_event_count: Annotated[int, Field(description="当前排队等待处理的事件数")] = 0
    loop_blocked_event_count: Annotated[int, Field(description="被防循环或异常高频联动阻断的事件数")] = 0
    latest_event: Annotated[EntryEvent | None, Field(description="最近一条事件排队、派发、去重、过期或防循环记录")] = (
        None
    )


@dataclass(frozen=True)
class Revision:
    """
    保存后的整图依据；轮次固定此身份。
    """

    workflow_id: str
    revision_id: str
    graph: Graph


@dataclass(frozen=True)
class SavedRevision(Revision):
    """
    保存命令的回执，记录相对预期修订发生变化的入口。
    """

    affected_entries: Annotated[tuple[EntryImpact, ...], Field(description="按入口列出本次保存的影响")]


@dataclass(frozen=True)
class Run:
    """
    同一手动触发身份重复请求返回原 run_id。
    """

    run_id: str
    workflow_id: str
    revision_id: str
    entry_id: Annotated[str, Field(description="发起本轮的入口身份")]
    node_ids: Annotated[tuple[str, ...], Field(description="本轮覆盖的数据节点，按拓扑序排列")]
    run_seconds: Annotated[int, Field(description="接纳时固定的最长轮次秒数")]
    result_seconds: Annotated[int, Field(description="接纳时固定的实时结果有效秒数")]
    plan_seconds: Annotated[int, Field(description="接纳时固定的计划有效秒数")]
    trigger_id: str
    started_at: datetime
    deadline: datetime
    ended_at: datetime | None
    status: Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"]
    scheduled_at: Annotated[datetime | None, Field(description="自动触发的预定整秒，手动轮次为空")] = None
    event_id: Annotated[str | None, Field(description="触发本轮的事件稳定身份，非事件轮次为空")] = None
    event_time: Annotated[datetime | None, Field(description="触发本轮的原始事件发生时刻，非事件轮次为空")] = None
    chain_id: Annotated[str | None, Field(description="本轮所属派生链稳定标识")] = None
    chain_path: Annotated[tuple[str, ...], Field(description="本轮所属派生链经过的入口路径")] = ()
    details_pruned: Annotated[
        bool,
        Field(description="普通逐股中间明细是否已按保留策略清理；受保护交易依据与节点摘要仍长期保留"),
    ] = False
    details_pruned_at: Annotated[
        datetime | None,
        Field(description="普通逐股中间明细按保留策略完成清理的时刻；未清理时为空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class RetentionSettings:
    """
    工作台统一的运行明细保留策略；仅约束非交易受保护的普通逐股中间明细。
    """

    detail_retention_days: Annotated[
        int | None,
        Field(ge=1, description="普通逐股中间明细保留天数；为空表示永久保留，默认 30 天"),
    ] = 30


type ResultStatus = Literal[
    "waiting",
    "running",
    "succeeded",
    "partial",
    "skipped",
    "disabled",
    "read_failed",
    "not_computable",
    "blocked",
    "timed_out",
    "expired",
    "interrupted",
    "failed",
]


@dataclass(frozen=True)
class PortResult:
    """
    单个节点输出端口在指定轮次中的原子交付结果；由 `(run_id, node_id, port_id)` 唯一确定。
    未连接的输出端口同样保留结果记录；正常空输入或零命中交付成功空集，节点失败时不发布可消费结果。
    """

    result_id: Annotated[str, Field(description="所属节点结果标识")]
    run_id: Annotated[str, Field(description="所属轮次标识")]
    node_id: Annotated[str, Field(description="所属节点标识")]
    port_id: Annotated[str, Field(description="输出端口稳定身份")]
    status: Annotated[ResultStatus, Field(description="本输出端口的发布状态；节点失败时不发布可消费结果")]
    total: Annotated[int, Field(ge=0, description="本出口交付的有效成员数；正常空输入或零命中为 0")]
    skipped_total: Annotated[
        int,
        Field(ge=0, description="本出口随带保留的不可计算成员数，用于下游三态集合运算，不计入有效成员"),
    ] = 0
    input_total: Annotated[
        int,
        Field(ge=0, description="本节点全部输入成员总数（出口命中占比分母）"),
    ] = 0
    hit_ratio: Annotated[
        float | None,
        Field(description="本出口命中占比（total / input_total）；全部输入数为 0 或节点未成功发布时为空"),
    ] = None


@dataclass(frozen=True)
class NodeResult:
    """
    节点单轮计算结果与全部输出端口的原子交付汇总；每轮每个节点至多计算一次。
    succeeded/partial 可消费有效成员；partial 另保留不可计算成员供下游判断未知归属。
    输出端口结果由 `(run_id, node_id, port_id)` 唯一定位，成员按出口分页；全部不可计算时不得作为合法空集消费。
    """

    result_id: str
    run_id: str
    node_id: str
    status: ResultStatus
    total: int
    deadline: datetime
    inputs: tuple[Stamp, ...]
    snapshot_ids: tuple[str, ...]
    problem: Problem | None
    skipped_total: Annotated[int, Field(description="不可计算的成员数，保留原因，不视为条件不满足或交易意图")] = 0
    input_total: Annotated[
        int,
        Field(ge=0, description="进入本节点的有效成员总数；源节点或持仓节点等于其产出成员总数"),
    ] = 0
    submission_problem: Annotated[Problem | None, Field(description="计算后交接批次受阻的原因")] = None
    ports: Annotated[
        tuple[PortResult, ...],
        Field(description="本节点全部输出端口（含未连接出口）的原子交付结果，按端口声明顺序排列"),
    ] = ()
    deadline_reason: Annotated[
        str | None,
        Field(description="当前生效截止时间的来源说明（如来源发布截止、本轮最长运行期限或实时结果有效期）"),
    ] = None
    watchlist_diff: Annotated[
        WatchlistDiff | None,
        Field(description="写入股票池节点成功执行后记录的结构化成员变更差异"),
    ] = None
    set_stats: Annotated[
        tuple[SetStatSummary, ...],
        Field(description="本节点求值产生的集合统计汇总（含有效样本数、缺失数与分母）"),
    ] = ()
    unit_risk_actions: Annotated[
        tuple[UnitRiskAction, ...],
        Field(description="单元控仓节点针对各目标单元产生的执行或预览记录"),
    ] = ()


type ConditionStatus = Literal["matched", "not_matched", "not_computable", "not_evaluated"]
type RouteStopReason = Literal["matched_rule", "fallback_other", "incomputable"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ComparisonMeasurement:
    """
    单次数值比较在轮次求值时观测到的两侧实测值快照，供历史复盘核对。
    """

    left_value: Annotated[float | None, Field(description="左侧操作数实测值；缺失或未求值时为空")] = None
    right_value: Annotated[float | None, Field(description="右侧操作数（或闭区间下限）实测值；缺失或未求值时为空")] = (
        None
    )
    upper_value: Annotated[float | None, Field(description="闭区间上限实测值；非 between 或未求值时为空")] = None
    left_stat: Annotated[SetStatSummary | None, Field(description="左侧为集合统计时的有效数、缺失数与分母快照")] = None
    right_stat: Annotated[SetStatSummary | None, Field(description="右侧为集合统计时的有效数、缺失数与分母快照")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ConditionEvaluation:
    """
    单个条件组或比较条件的三值求值快照，明确区分满足、明确不满足、不可计算与未求值（短路）。
    """

    kind: Annotated[Literal["group", "compare"], Field(description="对应条件节点类型")]
    status: Annotated[
        ConditionStatus,
        Field(
            description="求值状态：matched（满足）、not_matched（明确不满足）、not_computable（不可计算）、not_evaluated（未求值）"
        ),
    ]
    combine: Annotated[Literal["all", "any"] | None, Field(description="条件组的组合方式")] = None
    items: Annotated[
        tuple[ConditionEvaluation, ...],
        Field(description="条件组各子项的求值结果，与配置顺序一一对应；被短路项标记为 not_evaluated"),
    ] = ()
    problem: Annotated[
        Problem | None,
        Field(description="本项不可计算的原始原因；仅状态为 not_computable 时记录"),
    ] = None
    measurement: Annotated[
        ComparisonMeasurement | None,
        Field(description="数值比较条件的两侧实测值快照；未求值或非 compare 节点为空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class RuleEvaluation:
    """
    成员在条件分流单条规则上的判断快照，用于结果查询与路径追溯。
    """

    port_id: Annotated[str, Field(description="对应规则的稳定输出端口身份")]
    status: Annotated[
        ConditionStatus,
        Field(description="本规则整体求值状态：matched/not_matched/not_computable/not_evaluated"),
    ]
    condition: Annotated[ConditionEvaluation, Field(description="本规则根条件组的完整求值树")]
    passed: Annotated[
        bool | None, Field(description="命中后是否通过确认与放行方式；未命中、不可计算或未求值时为空")
    ] = None
    streak_count: Annotated[int | None, Field(description="本轮更新后的连续满足次数")] = None
    elapsed_seconds: Annotated[float | None, Field(description="本轮更新后的持续满足秒数")] = None
    hold_reason: Annotated[str | None, Field(description="命中但未放行的原因说明")] = None


type ConditionHistoryStatus = Literal["matched", "not_matched", "not_computable", "absent", "interrupted"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ConditionHistoryRecord:
    """
    单条筛选规则在同一工作流、同一指纹与交易日下针对单个证券（及可选单元）的正式条件历史。
    """

    workflow_id: str
    node_id: str
    port_id: str
    fingerprint: str
    unit_id: str
    security: Security
    trading_date: date
    streak_count: int = 0
    streak_started_at: datetime | None = None
    last_observed_at: datetime | None = None
    last_status: ConditionHistoryStatus | None = None
    passed_in_streak: bool = False
    seen_not_matched: bool = False


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class MemberHolding:
    """
    证券在单个交易单元下的持仓快照；跨分支汇合时按交易单元去重保留。
    """

    unit_id: Annotated[str, Field(description="所属交易单元标识")]
    shares: Annotated[int, Field(ge=0, description="当前总持仓股数")]
    sellable_shares: Annotated[int, Field(ge=0, description="当前可卖股数（已扣除预占）")]
    cost_price: Annotated[Decimal, Field(description="当前含费持仓成本（元/股）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class MemberOpenOrder:
    """
    证券在单个交易单元下的未终结在途委托快照；保留原单身份、来源交易节点、方向、限价、数量明细、状态与等待时间。
    """

    order_id: Annotated[str, Field(description="本地原单稳定身份")]
    plan_id: Annotated[str, Field(description="对应固定计划身份")]
    workflow_id: Annotated[str, Field(description="来源工作流身份")]
    source_node_id: Annotated[str, Field(description="来源交易节点身份")]
    unit_id: Annotated[str, Field(description="所属交易单元标识")]
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境")]
    side: Annotated[Side, Field(description="买卖方向")]
    order_price: Annotated[Decimal, Field(description="委托限价（元/股）")]
    order_shares: Annotated[int, Field(ge=0, description="申报股数")]
    filled_shares: Annotated[int, Field(ge=0, description="已成交股数")]
    remaining_shares: Annotated[int, Field(ge=0, description="未成交余量股数")]
    status: Annotated[str, Field(description="委托当前状态")]
    submitted_at: Annotated[datetime, Field(description="委托提交或本地生效时刻")]
    wait_seconds: Annotated[float, Field(ge=0, description="截至本节点采集时刻的等待秒数")]


type CancelActionOutcome = Literal["preview", "requested", "confirmed", "already_requested", "rejected", "unknown"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class MemberCancelAction:
    """
    撤单节点针对单笔在途原单产生的预览或撤单执行记录；许可关闭时仅预览而不请求终端撤单。
    """

    order_id: Annotated[str, Field(description="目标本地原单稳定身份")]
    plan_id: Annotated[str, Field(description="对应固定计划身份")]
    workflow_id: Annotated[str, Field(description="原单所属工作流身份")]
    source_node_id: Annotated[str, Field(description="原单来源交易节点身份")]
    unit_id: Annotated[str, Field(description="所属交易单元标识")]
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境")]
    side: Annotated[Side, Field(description="买卖方向")]
    order_price: Annotated[Decimal, Field(description="委托限价（元/股）")]
    order_shares: Annotated[int, Field(ge=0, description="申报股数")]
    filled_shares: Annotated[int, Field(ge=0, description="已成交股数")]
    remaining_shares: Annotated[int, Field(ge=0, description="发起撤单时的未成交余量股数")]
    wait_seconds: Annotated[float, Field(ge=0, description="发起撤单时的等待秒数")]
    outcome: Annotated[
        CancelActionOutcome,
        Field(description="撤单处理结果：preview/requested/confirmed/already_requested/rejected/unknown"),
    ]
    reason: Annotated[str | None, Field(description="预览、跳过或失败原因说明")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ComputedValue:
    """
    上游计算节点固定下来的单个命名计算结果；同源按 (source_node_id, name) 去重，异源同名可区分。
    """

    source_node_id: Annotated[str, Field(description="产生该字段的计算节点身份")]
    source_node_name: Annotated[str, Field(description="计算时的节点展示名")]
    name: Annotated[str, Field(description="命名字段名称")]
    value: Annotated[float | None, Field(description="固定下来的有限数值；单股不可计算时为空")] = None
    unit: Annotated[ValueUnit, Field(description="展示单位提示")] = "number"
    computed_at: Annotated[datetime | None, Field(description="固定该结果的实际计算时刻")] = None
    problem: Annotated[Problem | None, Field(description="单股字段不可计算原因；成功时为空")] = None
    stat_summary: Annotated[SetStatSummary | None, Field(description="集合统计字段的有效样本数、缺失数与分母快照")] = (
        None
    )


@dataclass(frozen=True)
class Member:
    """
    节点历史成员；按市场和代码确定证券身份，保存来源、各单元持仓、选定快照输出、条件分流求值记录和原名次，不重新抓行情。
    """

    subject: Subject
    source_ids: tuple[str, ...]
    outputs: Annotated[
        dict[str, dict[str, float]],
        Field(description="按公式快照身份及输出名称保存数值，不按当前公式重算"),
    ]
    evaluations: Annotated[
        tuple[RuleEvaluation, ...],
        Field(description="条件分流各规则按配置顺序的三值求值记录"),
    ]
    score: float | None
    rank: int | None
    sort_node_id: str | None
    shares: int | None
    problem: Annotated[Problem | None, Field(description="成员不可计算的原始原因；为空表示有效计算成员")] = None
    trade_restricted: Annotated[
        bool,
        Field(description="成员是否源自不可计算出口且尚未经独立有效替代判断解除交易资格限制"),
    ] = False
    matched_port_id: Annotated[
        str | None,
        Field(description="本条分流记录的实际出口，同一成员可以有多条出口记录"),
    ] = None
    stop_reason: Annotated[
        RouteStopReason | None,
        Field(description="互斥匹配的停止原因，独立匹配为空"),
    ] = None
    strategy_hit_count: Annotated[
        int | None,
        Field(description="按参与合并的不同外部策略完整原始快照统计的命中数；缺少必要快照时为空"),
    ] = None
    holdings: Annotated[
        tuple[MemberHolding, ...],
        Field(description="该证券在各交易单元下的持仓快照，按交易单元标识有序且不重复"),
    ] = ()
    computed_fields: Annotated[
        tuple[ComputedValue, ...],
        Field(description="上游计算节点固定下来的命名字段结果，按 (source_node_id, name) 去重保留"),
    ] = ()
    unit_ids: Annotated[
        tuple[str, ...],
        Field(description="本成员归属或分单元筛选通过的交易单元标识；空元组表示未限定单元"),
    ] = ()
    watchlist_snapshot: Annotated[
        WatchlistMember | None,
        Field(description="来自股票池节点读取时携带的冻结入池快照，供下游比较入池价、名次、评分及命名快照字段"),
    ] = None
    order_event: Annotated[
        OrderEventFacts | None,
        Field(description="来自委托事件入口携带的冻结成交或终结事实，供下游引用事件字段"),
    ] = None
    unit_risk_event: Annotated[
        UnitRiskEventFacts | None,
        Field(description="来自单元风控变化入口携带的冻结收紧与超仓事实，供下游引用事件字段"),
    ] = None
    open_orders: Annotated[
        tuple[MemberOpenOrder, ...],
        Field(description="该证券在各交易单元下的未终结在途委托快照，按原单身份去重"),
    ] = ()
    cancel_actions: Annotated[
        tuple[MemberCancelAction, ...],
        Field(description="撤单节点针对该证券产生的预览或撤单执行记录"),
    ] = ()

    @property
    def security(self) -> Security:
        """
        返回候选或持仓对应的证券。
        """
        return self.subject.security if isinstance(self.subject, PositionKey) else self.subject

    def with_name(self, name: str | None) -> Member:
        """
        仅为尚无简称的证券补充本轮已知名称，不改变持仓归属。
        """
        if self.security.name or not name:
            return self
        security = replace(self.security, name=name)
        subject = replace(self.subject, security=security) if isinstance(self.subject, PositionKey) else security
        return replace(self, subject=subject)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class MemberTraceHop:
    """
    单个成员在指定轮次中经过某一节点时的持久化轨迹与判断快照，不重新抓行情或重算。
    """

    node_id: Annotated[str, Field(description="节点标识")]
    node_kind: Annotated[str, Field(description="原修订中的节点类型")]
    result_id: Annotated[str, Field(description="对应节点结果标识")]
    result_status: Annotated[ResultStatus, Field(description="对应节点结果的执行状态")]
    node_name: Annotated[str, Field(description="原修订中的节点展示名称")] = ""
    port_id: Annotated[
        str | None,
        Field(description="成员实际离开的输出端口身份；终端节点为空"),
    ] = None
    member_kind: Annotated[
        Literal["delivered", "skipped"],
        Field(description="成员在该节点/出口的持久化类别：delivered（实际交付）或 skipped（本节点不可计算或交易拦截）"),
    ] = "delivered"
    matched_port_id: Annotated[
        str | None,
        Field(description="条件分流确定的实际去向输出端口身份；非条件分流节点为空"),
    ] = None
    stop_reason: Annotated[
        RouteStopReason | None,
        Field(description="互斥匹配的停止原因，独立匹配为空"),
    ] = None
    evaluations: Annotated[
        tuple[RuleEvaluation, ...],
        Field(description="条件分流按原修订规则顺序的三值求值记录"),
    ] = ()
    outputs: Annotated[
        dict[str, dict[str, float]],
        Field(description="该节点持久化的公式快照输出实测值"),
    ] = field(default_factory=dict)
    snapshot_ids: Annotated[
        tuple[str, ...],
        Field(description="该节点在该轮次冻结的公式快照标识列表"),
    ] = ()
    rank: Annotated[int | None, Field(description="成员在该节点携带的名次")] = None
    score: Annotated[float | None, Field(description="成员在该节点携带的评分")] = None
    shares: Annotated[int | None, Field(description="成员在该节点携带的汇总持仓股数")] = None
    strategy_hit_count: Annotated[
        int | None,
        Field(description="按参与合并的不同外部策略完整原始快照统计的命中数"),
    ] = None
    source_ids: Annotated[
        tuple[str, ...],
        Field(description="该证券在该节点携带的选股来源策略标识列表"),
    ] = ()
    holdings: Annotated[
        tuple[MemberHolding, ...],
        Field(description="该证券在该节点携带的各交易单元持仓快照（含成本、股数与可卖量）"),
    ] = ()
    computed_fields: Annotated[
        tuple[ComputedValue, ...],
        Field(description="成员在该节点携带的命名计算字段结果"),
    ] = ()
    unit_ids: Annotated[
        tuple[str, ...],
        Field(description="成员在该节点通过的交易单元标识列表"),
    ] = ()
    watchlist_snapshot: Annotated[
        WatchlistMember | None,
        Field(description="成员携带的冻结入池快照"),
    ] = None
    order_event: Annotated[
        OrderEventFacts | None,
        Field(description="成员携带的冻结委托事件事实"),
    ] = None
    unit_risk_event: Annotated[
        UnitRiskEventFacts | None,
        Field(description="成员携带的冻结单元风控变化事件事实"),
    ] = None
    open_orders: Annotated[
        tuple[MemberOpenOrder, ...],
        Field(description="成员携带的在途委托快照"),
    ] = ()
    cancel_actions: Annotated[
        tuple[MemberCancelAction, ...],
        Field(description="成员在该节点的撤单预览或执行记录"),
    ] = ()
    trade_restricted: Annotated[
        bool,
        Field(description="成员在该节点离开时是否仍受交易资格限制"),
    ] = False
    problem: Annotated[
        Problem | None,
        Field(description="成员在该节点不可计算或交易拦截的原始原因"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class MemberTrace:
    """
    单个成员在指定轮次中的完整实际路径与各节点判断依据，完全基于原修订与持久化结果回放，不触发行情读取。
    """

    run_id: Annotated[str, Field(description="轮次标识")]
    revision_id: Annotated[str, Field(description="轮次执行时冻结的原工作流修订标识")]
    subject: Annotated[Subject, Field(description="被追溯的证券或持仓主体")]
    node_ids: Annotated[
        tuple[str, ...],
        Field(description="成员实际经过的节点标识（按轮次拓扑顺序）"),
    ] = ()
    edge_ids: Annotated[
        tuple[str, ...],
        Field(description="成员实际穿过的连线标识"),
    ] = ()
    hops: Annotated[
        tuple[MemberTraceHop, ...],
        Field(description="成员在各经过节点上的出口去向、实测值与判断树详情"),
    ] = ()


@dataclass(frozen=True)
class SubmissionPermissions:
    """
    单个工作流轮次在实盘与模拟两个交易环境上各自具备的提交授权状态。
    """

    live: bool
    simulated: bool

    def allows(self, environment: TradingEnvironment) -> bool:
        """
        判断指定交易环境在本轮是否允许提交。
        """
        return self.live if environment == "live" else self.simulated


class WorkflowGate(Protocol):
    """
    P04 供 P06 在规划与发送前同一事务重验图、轮次、按环境授权与依据期限；拒绝抛 Rejected。
    """

    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions: ...
    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None: ...
