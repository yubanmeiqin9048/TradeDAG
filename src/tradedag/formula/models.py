from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Protocol, runtime_checkable

from pydantic import ConfigDict, Field, with_config
from tradedag_sdk.data import DragonBoard, History, InputSpec, LimitEvents, Quote, SecurityFacts, Stamp
from tradedag_sdk.types import PositionKey, Problem, Security, Subject

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import EntryImpact, Form

type ValueUnit = Literal["number", "percent", "yuan", "shares", "days", "seconds"]
type FormulaInputMode = Literal["none", "closed_day", "kline"]
type SetStatKind = Literal["count", "match_count", "match_ratio", "sum", "avg", "max", "min", "share_of_sum"]
type FieldNamespace = Literal[
    "market",
    "source",
    "advice",
    "watchlist",
    "watchlist_field",
    "unit",
    "position",
    "trade",
    "open_order",
    "event",
    "computed",
    "sort",
]


@dataclass(frozen=True)
class Parameter:
    """
    参数默认值及闭区间；整数参数不得用非整数代替。
    """

    name: str
    kind: Annotated[Literal["integer", "number"], Field(description="参数类型：整数或实数")]
    default: float
    minimum: float
    maximum: float


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class KlineInput:
    """
    公式引用或内联表达式的 K 线行情口径配置；仅递推或无界回看计算指定 window，固定窗口计算留空由后端按参数推导。
    """

    period: Annotated[Literal["day", "1m", "5m", "15m", "30m", "60m"], Field(description="K 线周期")] = "day"
    adjustment: Annotated[Literal["none", "forward", "backward"], Field(description="复权方式")] = "none"
    include_in_progress: Annotated[bool, Field(description="是否包含当前未完成的进行中 K 线")] = False
    window: Annotated[
        int | None,
        Field(ge=1, description="递推预热或无界回看窗口根数；仅递推/累计公式填写，固定窗口公式必须为空"),
    ] = None

    def to_market_spec(self, bars: int) -> InputSpec:
        """
        结合公式推导出的最低实际根数构造行情读取契约 InputSpec。
        """
        return InputSpec(self.period, self.adjustment, self.include_in_progress, bars)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FormulaInputRequirement:
    """
    后端按公式 AST 推导的行情输入口径需求，替代前端离线词法数据流猜测。
    """

    mode: Annotated[
        FormulaInputMode,
        Field(description="所需行情输入模式：none 无需 K 线、closed_day 仅已收盘日线、kline 需 K 线参数"),
    ] = "none"
    uses_history: Annotated[bool, Field(description="是否依赖历史 K 线序列或窗口函数")] = False
    uses_event_fields: Annotated[bool, Field(description="是否依赖逐日涨停/封单/龙虎榜事件字段")] = False
    uses_dragon_board: Annotated[bool, Field(description="是否依赖龙虎榜上榜事件（最多回看 60 日）")] = False
    uses_position_fields: Annotated[bool, Field(description="是否依赖持仓字段")] = False
    uses_recursive_window: Annotated[
        bool,
        Field(description="是否依赖递推（EMA/SMA）或无界回看/累计窗口，需显式配置预热/回看根数"),
    ] = False
    minimum_bars: Annotated[int, Field(ge=0, description="默认参数下所需的最低 K 线或事件回看根数")] = 0


@dataclass(frozen=True)
class Output:
    """
    多输出按名称选择，信号仅允许 0 或 1。
    """

    name: str
    kind: Annotated[Literal["number", "signal"], Field(description="输出类型：数值或 0/1 信号")]
    input_requirement: Annotated[
        FormulaInputRequirement,
        Field(description="后端按该命名输出 AST 推导的行情输入需求"),
    ] = field(default_factory=FormulaInputRequirement)


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Definition:
    """
    当前且唯一可编辑的定义；无版本发布或升级标识。
    """

    formula_id: str
    name: str
    text: str
    parameters: tuple[Parameter, ...]
    outputs: Annotated[tuple[Output, ...], Field(description="命名输出；为空时以末尾未命名表达式直接作筛选条件")]
    archived: bool = False
    builtin: Annotated[bool, Field(description="是否为工作台内置只读公式模板")] = False
    input_requirement: Annotated[
        FormulaInputRequirement,
        Field(description="后端按公式全部输出推导的行情输入需求"),
    ] = field(default_factory=FormulaInputRequirement)


@dataclass(frozen=True)
class SavedFormula:
    """
    同一事务保存的定义及当时引用它的入口。
    """

    definition: Annotated[Definition, Field(description="本次命令保存的公式定义")]
    affected_entries: Annotated[tuple[EntryImpact, ...], Field(description="下一轮使用新公式快照的入口，按身份去重")]


class FormulaValidation(Form):
    """
    公式语法与参数校验通过结果；附带后端 AST 推导的行情输入需求，不通过返回带定位的 Problem。
    """

    valid: Literal[True] = Field(description="整份公式定义合法，尚未保存")
    input_requirement: FormulaInputRequirement = Field(description="后端按公式 AST 推导的行情输入需求")


class BatchTrialItem(Form):
    """
    单只证券或单份持仓的试算输入、输出、匹配结果与定位错误。
    """

    subject: Subject = Field(description="试算证券或持仓身份")
    security_name: str | None = Field(default=None, description="证券名称（若可读）")
    status: Literal["ok", "matched", "not_matched", "not_computable"] = Field(
        description="试算状态：ok 数值有效、matched 条件满足、not_matched 明确不满足、not_computable 不可计算"
    )
    inputs: dict[str, float | None] = Field(default_factory=dict, description="本次参与计算的输入字段与参数实测值快照")
    outputs: dict[str, float] = Field(default_factory=dict, description="命名输出或单表达式计算结果")
    matched: bool | None = Field(default=None, description="信号或条件公式的布尔判定；数值输出为空")
    problem: Problem | None = Field(
        default=None,
        description="单对象不可计算原因及行列/字段定位（明确区分 warmup_short、history_short、missing_input 等）",
    )


class BatchTrialResponse(Form):
    """
    单股、单份持仓或集合批量试算汇总结果与行情采集依据。
    """

    evaluated_at: datetime = Field(description="本次试算实际取数时刻")
    reference_security: Security | None = Field(default=None, description="指定了参考证券或指数时返回其身份")
    total: int = Field(description="参与试算的对象总数")
    succeeded: int = Field(description="得到明确结果的对象数")
    not_computable: int = Field(description="单对象不可计算数量")
    items: tuple[BatchTrialItem, ...] = Field(description="逐对象试算输入、输出与错误明细")
    stamps: tuple[Stamp, ...] = Field(default=(), description="本次试算使用的行情采集依据")


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ConstantValue:
    """
    固定数值常量；百分比字段与比率阈值以比例存储（如 0.2 表示 20%）。
    """

    value: Annotated[float, Field(description="有限常量数值；百分比以比例口径存储")]
    unit: Annotated[ValueUnit, Field(description="界面展示与输入换算单位提示")] = "number"
    kind: Annotated[Literal["constant"], Field(description="常量值类型标记")] = "constant"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FieldRefValue:
    """
    直接引用行情、持仓、来源、排序或上游命名计算字段；行情字段可指定其他证券或指数。
    """

    namespace: Annotated[FieldNamespace, Field(description="字段命名空间")]
    field: Annotated[str, Field(description="字段标识或命名计算字段名")]
    unit_scope: Annotated[
        Literal["current", "fixed"],
        Field(description="持仓或单元字段作用域：当前归属单元或固定指定单元"),
    ] = "current"
    unit_id: Annotated[str | None, Field(description="固定交易单元标识；仅 unit_scope=fixed 时有效")] = None
    source_node_id: Annotated[
        str | None,
        Field(description="异源同名计算字段消歧用的来源计算节点标识；无重名时可省略"),
    ] = None
    security: Annotated[Security | None, Field(description="可选的基准证券或指数；为空表示当前股票")] = None
    fallback: Annotated[
        ValueSpec | None,
        Field(description="单股该字段缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Annotated[Literal["field"], Field(description="字段引用类型标记")] = "field"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ExpressionValue:
    """
    与公式库共用通达信子集的内联表达式；支持百分号字面量、字段、历史末值混算及 COALESCE 缺失回退。
    """

    text: Annotated[str, Field(min_length=1, description="通达信子集表达式文本")]
    input_spec: Annotated[
        KlineInput | None,
        Field(description="涉及历史 K 线或逐日事件时使用的周期、复权、进行中 K 线及可选预热窗口口径"),
    ] = None
    security: Annotated[Security | None, Field(description="可选的基准证券或指数；为空表示当前股票")] = None
    fallback: Annotated[
        ValueSpec | None,
        Field(description="单股输入缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Annotated[Literal["expression"], Field(description="内联表达式类型标记")] = "expression"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FormulaUse:
    """
    一次公式引用共用实际参数、输入规范和可选基准证券；outputs 为空时使用末尾未命名信号。
    """

    formula_id: Annotated[str, Field(description="公式身份")]
    outputs: Annotated[tuple[str, ...], Field(description="不重复的选定输出名称；为空时使用末尾未命名信号")]
    parameters: Annotated[
        dict[str, ValueSpec],
        Field(description="所有输出共用的显式实际参数，统一以 ValueSpec 表达"),
    ]
    inputs: Annotated[
        KlineInput | None,
        Field(description="依赖历史 K 线或逐日事件时的行情输入口径；无历史依赖时为空"),
    ] = None
    security: Annotated[Security | None, Field(description="可选的基准证券或指数；为空表示针对当前股票")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FormulaOutputValue:
    """
    引用公式库的指定命名输出或末尾未命名信号；基准证券由 use.security 指定，可配置单股缺失回退。
    """

    use: Annotated[FormulaUse, Field(description="包含所选输出、参数绑定、行情口径与可选基准证券的公式引用")]
    output: Annotated[str | None, Field(description="所选命名输出名称；为空时使用末尾未命名信号")] = None
    fallback: Annotated[
        ValueSpec | None,
        Field(description="单股输入缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Annotated[Literal["formula"], Field(description="公式输出值类型标记")] = "formula"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Comparison:
    """
    一项数值比较的运算符与右操作数（或闭区间下限、上限操作数）；仅 between 使用上限且包含两个端点。
    """

    operator: Annotated[Literal["eq", "ne", "gt", "ge", "lt", "le", "between"], Field(description="比较运算符")]
    threshold: Annotated[
        ValueSpec,
        Field(description="右操作数（阈值或闭区间下限，可为常量、字段、表达式、公式输出或集合统计）"),
    ]
    upper: Annotated[
        ValueSpec | None,
        Field(description="闭区间上限操作数；仅 between 运算符允许非空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CompareCondition:
    """
    统一数值操作数比较条件：左侧与右侧（及 between 上限）均可独立选择常量、字段、内联表达式、公式输出或集合统计。
    """

    left: Annotated[ValueSpec, Field(description="左侧数值操作数")]
    comparison: Annotated[Comparison, Field(description="比较运算符与右侧（及闭区间上限）数值操作数")]
    kind: Annotated[Literal["compare"], Field(description="比较条件类型标记")] = "compare"


type Condition = CompareCondition
type ConditionNode = Annotated[
    CompareCondition | ConditionGroup,
    Field(discriminator="kind"),
]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ConditionGroup:
    """
    可嵌套的条件组；组内各项按配置顺序使用三值逻辑短路求值。
    """

    combine: Annotated[Literal["all", "any"], Field(description="组内各项全部满足（且）或任一满足（或）")] = "all"
    items: Annotated[
        tuple[ConditionNode, ...],
        Field(description="按配置顺序排列的条件项或子条件组，至少一项"),
    ] = ()
    kind: Annotated[Literal["group"], Field(description="条件组类型标记")] = "group"


def iter_conditions(group: ConditionGroup) -> Iterator[Condition]:
    """
    按配置深度优先顺序遍历条件组及其全部嵌套子组中的叶子条件。

    :param group: 待遍历的条件组。
    :return: 按配置顺序产出的叶子条件迭代器。
    """
    for item in group.items:
        if isinstance(item, ConditionGroup):
            yield from iter_conditions(item)
        else:
            yield item


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class SetStatValue:
    """
    面向当前节点输入集合的统计值；数值统计按有效样本计算，条件占比以明确判断数为分母，空集数量为零，无有效样本或零分母不可计算。
    """

    stat: Annotated[
        SetStatKind,
        Field(description="集合统计类型：成员数、条件计数/占比、合计、均值、极值或个体占总和比例"),
    ]
    target: Annotated[
        ValueSpec | None,
        Field(description="合计、均值、极值或个体占比的目标值来源"),
    ] = None
    condition: Annotated[
        ConditionGroup | None,
        Field(description="条件计数与条件占比使用的条件组"),
    ] = None
    fallback: Annotated[
        ValueSpec | None,
        Field(description="统计结果不可计算时的显式替代值；不得掩盖公共读取故障"),
    ] = None
    kind: Annotated[Literal["set_stat"], Field(description="集合统计值类型标记")] = "set_stat"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class SetStatSummary:
    """
    集合统计在轮次求值时的有效样本数、缺失数、分母与汇总值快照，供节点结果与计算字段追溯。
    """

    stat: Annotated[SetStatKind, Field(description="集合统计类型")]
    valid_count: Annotated[int, Field(ge=0, description="参与统计的有效样本数；条件占比以此为分母")]
    missing_count: Annotated[int, Field(ge=0, description="因输入缺失或不可计算未纳入统计的样本数")]
    input_total: Annotated[int, Field(ge=0, description="当前节点输入集合总样本数")]
    label: Annotated[str, Field(description="字段名或统计展示名称")] = ""
    matched_count: Annotated[int | None, Field(ge=0, description="条件计数或条件占比中满足条件的样本数")] = None
    denominator: Annotated[float | None, Field(description="占比或均值统计使用的实际分母")] = None
    value: Annotated[float | None, Field(description="整批标量统计值；个体占比或不可计算时为空")] = None
    problem: Annotated[Problem | None, Field(description="统计不可计算时的原因；成功时为空")] = None


type ValueSpec = Annotated[
    ConstantValue | FieldRefValue | ExpressionValue | FormulaOutputValue | SetStatValue,
    Field(discriminator="kind"),
]


def iter_value_spec_uses(spec: ValueSpec) -> Iterator[FormulaUse]:
    """
    深度遍历统一 ValueSpec 中引用的全部 FormulaUse（含动态参数、集合统计与回退值）。
    """
    if isinstance(spec, FormulaOutputValue):
        yield spec.use
        for param in spec.use.parameters.values():
            yield from iter_value_spec_uses(param)
        if spec.fallback is not None:
            yield from iter_value_spec_uses(spec.fallback)
    elif isinstance(spec, SetStatValue):
        if spec.target is not None:
            yield from iter_value_spec_uses(spec.target)
        if spec.condition is not None:
            for cond in iter_conditions(spec.condition):
                yield from iter_value_spec_uses(cond.left)
                yield from iter_value_spec_uses(cond.comparison.threshold)
                if cond.comparison.upper is not None:
                    yield from iter_value_spec_uses(cond.comparison.upper)
        if spec.fallback is not None:
            yield from iter_value_spec_uses(spec.fallback)
    elif isinstance(spec, (FieldRefValue, ExpressionValue)) and spec.fallback is not None:
        yield from iter_value_spec_uses(spec.fallback)


@dataclass(frozen=True)
class Reference:
    """
    定位当前保存修订中每一处引用，含候选/持仓上下文。
    """

    workflow_id: str
    revision_id: str
    node_id: str
    context: Literal["candidate", "position"]
    use: FormulaUse
    entries: Annotated[tuple[EntryImpact, ...], Field(description="覆盖此引用的入口，未连接子图为空")] = ()


@dataclass(frozen=True)
class FormulaSnapshot:
    """
    轮次内固定的公式内容及引用；历史按 snapshot_id 读取而非重算。
    """

    snapshot_id: str
    run_id: str
    definition: Definition
    use: FormulaUse


@dataclass(frozen=True)
class PositionContext:
    """
    剩余份额的含费成本（元/股）、持有日数、当前收益率（比例，0.2 表示 20%）。未请求日数为空，不以零代替。
    """

    position: PositionKey
    cost_price: Decimal
    earliest_buy_date: date
    held_days: int | None
    return_pct: Decimal | None
    holding_high: Decimal | None = None


@dataclass(frozen=True)
class FormulaInputs:
    """
    单个对象的依赖闭包输入；无依赖的输入可省略，不得逐股再联网补值。
    """

    subject: Subject
    history: History | None
    current: Quote | None
    position: PositionContext | None
    facts: SecurityFacts | None = None
    limit_events: LimitEvents | None = None
    dragon_boards: tuple[DragonBoard, ...] = ()
    variables: dict[str, float | Problem] = field(default_factory=dict)
    parameter_values: dict[str, float | Problem] = field(default_factory=dict)


@dataclass(frozen=True)
class Dependencies:
    """
    所选输出所需的具名字段和最低实际根数；当前/持仓字段不能广播为历史。
    """

    history_fields: tuple[str, ...]
    current_fields: tuple[str, ...]
    position_fields: tuple[str, ...]
    minimum_bars: int
    fact_fields: tuple[str, ...] = ()
    constant_only: Annotated[
        bool,
        Field(description="所选输出是否仅依赖常量或参数、不引用任何证券行情、事实、代码或持仓数据"),
    ] = False
    constant_outputs: Annotated[
        tuple[str, ...],
        Field(description="在所选命名输出中，仅依赖常量或参数的输出名称"),
    ] = ()
    signal_outputs: Annotated[
        tuple[str, ...],
        Field(description="在所选命名输出中，输出类型为信号（仅允许 0 或 1）的输出名称"),
    ] = ()
    event_days: int = 0
    board_days: int = 0
    needs_sealed: bool = False
    variable_fields: tuple[str, ...] = ()
    dynamic_parameters: tuple[str, ...] = ()


@runtime_checkable
class References(Protocol):
    """
    在公式服务给定事务内读取全部已保存工作流引用，不自开事务。
    """

    def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]: ...


class Formulas(Protocol):
    """
    供整图保存、轮次启动和公式节点调用；不可计算抛定位后的 Rejected。
    """

    def validate_use(
        self, tx: ReadTx, use: FormulaUse, context: Literal["candidate", "position"]
    ) -> Dependencies | None: ...

    def snapshot(self, tx: WriteTx, run_id: str, use: FormulaUse) -> FormulaSnapshot: ...

    def dependencies(self, definition: Definition, use: FormulaUse) -> Dependencies: ...

    def evaluate(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]: ...

    def matches(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> bool: ...


__all__ = [
    "BatchTrialItem",
    "BatchTrialResponse",
    "CompareCondition",
    "Comparison",
    "Condition",
    "ConditionGroup",
    "ConditionNode",
    "ConstantValue",
    "Definition",
    "Dependencies",
    "ExpressionValue",
    "FieldNamespace",
    "FieldRefValue",
    "FormulaInputMode",
    "FormulaInputRequirement",
    "FormulaInputs",
    "FormulaOutputValue",
    "FormulaSnapshot",
    "FormulaUse",
    "FormulaValidation",
    "Formulas",
    "KlineInput",
    "Output",
    "Parameter",
    "PositionContext",
    "Reference",
    "References",
    "SavedFormula",
    "SetStatKind",
    "SetStatSummary",
    "SetStatValue",
    "ValueSpec",
    "ValueUnit",
    "iter_conditions",
    "iter_value_spec_uses",
]
