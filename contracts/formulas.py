"""
P03 当前公式及其对 P04 暴露的纯计算接口。实际参数由引用持有，预设不参与运行。
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import EntryImpact, PositionKey, Subject
from .data import DragonBoard, History, InputSpec, LimitEvents, Quote, SecurityFacts
from .runtime import ReadTx, WriteTx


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


@dataclass(frozen=True)
class FormulaUse:
    """
    一次公式引用共用实际参数和输入规范；仅筛选公式不选择命名输出。
    """

    formula_id: Annotated[str, Field(description="公式身份")]
    outputs: Annotated[tuple[str, ...], Field(description="不重复的选定输出名称；仅筛选公式为空")]
    parameters: Annotated[dict[str, float], Field(description="所有输出共用的显式实际参数")]
    inputs: Annotated[InputSpec, Field(description="所有输出共用的行情输入规范")]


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
    剩余份额的含费成本（元/股）、持有日数、当前收益率（百分数）。未请求日数为空，不以零代替。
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
