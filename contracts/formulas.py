"""
P03 当前公式、统一值规范及其对 P04 暴露的纯计算接口。实际参数由引用持有，预设不参与运行。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import EntryImpact, PositionKey, Problem, Security, Subject
from .data import DragonBoard, History, InputSpec, LimitEvents, Quote, SecurityFacts
from .runtime import ReadTx, WriteTx

type ValueUnit = Literal["number", "percent", "yuan", "shares", "days", "seconds"]
type FieldNamespace = Literal[
    "market",
    "source",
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
    kind: Literal["integer", "number"]
    default: float
    minimum: float
    maximum: float


@dataclass(frozen=True)
class Output:
    """
    多输出按名称选择，信号仅允许 0 或 1。
    """

    name: str
    kind: Literal["number", "signal"]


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


@dataclass(frozen=True)
class SavedFormula:
    """
    同一事务保存的定义及当时引用它的入口。
    """

    definition: Annotated[Definition, Field(description="本次命令保存的公式定义")]
    affected_entries: Annotated[tuple[EntryImpact, ...], Field(description="下一轮使用新公式快照的入口，按身份去重")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ConstantValue:
    """
    固定数值常量；百分比字段与比率阈值以比例存储（如 0.2 表示 20%）。
    """

    value: Annotated[float, Field(description="有限常量数值；百分比以比例口径存储")]
    unit: Annotated[ValueUnit, Field(description="界面展示与输入换算单位提示")] = "number"
    kind: Literal["constant"] = "constant"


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
    input_spec: Annotated[InputSpec | None, Field(description="历史行情字段使用的 K 线口径")] = None
    fallback: Annotated[
        ValueSpec | float | None,
        Field(description="单股该字段缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Literal["field"] = "field"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class ExpressionValue:
    """
    与公式库共用通达信子集的内联表达式；支持百分号字面量、字段、历史末值混算及 COALESCE 缺失回退。
    """

    text: Annotated[str, Field(min_length=1, description="通达信子集表达式文本")]
    input_spec: Annotated[
        InputSpec | None,
        Field(description="涉及历史 K 线时使用的周期、复权、进行中 K 线及窗口口径"),
    ] = None
    security: Annotated[Security | None, Field(description="可选的基准证券或指数；为空表示当前股票")] = None
    fallback: Annotated[
        ValueSpec | float | None,
        Field(description="单股输入缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Literal["expression"] = "expression"


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FormulaUse:
    """
    一次公式引用共用实际参数、输入规范和可选基准证券；outputs 为空时使用末尾未命名信号。
    """

    formula_id: Annotated[str, Field(description="公式身份")]
    outputs: Annotated[tuple[str, ...], Field(description="不重复的选定输出名称；为空时使用末尾未命名信号")]
    parameters: Annotated[
        dict[str, float | ValueSpec],
        Field(description="所有输出共用的显式实际参数；支持常量数值或统一 ValueSpec"),
    ]
    inputs: Annotated[InputSpec, Field(description="所有输出共用的行情输入规范")]
    security: Annotated[Security | None, Field(description="可选的基准证券或指数；为空表示针对当前股票")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class FormulaOutputValue:
    """
    引用公式库的指定命名输出或末尾未命名信号；可覆盖基准证券并指定单股缺失回退。
    """

    use: Annotated[FormulaUse, Field(description="包含所选输出、参数绑定与行情口径的公式引用")]
    output: Annotated[str | None, Field(description="所选命名输出名称；为空时使用末尾未命名信号")] = None
    security: Annotated[
        Security | None,
        Field(description="可选的基准证券或指数（优先于 use.security）；为空表示当前股票"),
    ] = None
    fallback: Annotated[
        ValueSpec | float | None,
        Field(description="单股输入缺失时的显式替代值；不得掩盖公共行情故障"),
    ] = None
    kind: Literal["formula"] = "formula"


type ValueSpec = Annotated[
    ConstantValue | FieldRefValue | ExpressionValue | FormulaOutputValue,
    Field(discriminator="kind"),
]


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


class References(Protocol):
    """
    P04 在 P03 给定事务内读取全部已保存引用，不自开事务。
    """

    def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]: ...


class Formulas(Protocol):
    """
    P03 供整图保存、轮次启动和公式节点调用；不可计算抛定位后的 Rejected。
    """

    def validate_use(
        self, tx: ReadTx, use: FormulaUse, context: Literal["candidate", "position"]
    ) -> Dependencies | None: ...
    def snapshot(self, tx: WriteTx, run_id: str, use: FormulaUse) -> FormulaSnapshot: ...
    def dependencies(self, definition: Definition, use: FormulaUse) -> Dependencies: ...
    def evaluate(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]: ...
    def matches(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> bool: ...
