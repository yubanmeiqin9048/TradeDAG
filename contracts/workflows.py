"""
P04 工作流、修订、轮次及完整节点结果的稳定合同。配置关联不是 DAG 中的连线。
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field

from .common import Problem, Subject
from .data import Stamp
from .formulas import FormulaUse


@dataclass(frozen=True)
class TriggerNode:
    """
    手动运行入口；入口身份跨修订保持，名称只用于展示。
    """

    kind: Literal["trigger"]
    trigger_id: str
    name: str


@dataclass(frozen=True)
class SourceNode:
    """
    选择外部策略；发布、计批及轮询规则由来源模块管理。
    """

    kind: Literal["source"]
    strategy_id: str


@dataclass(frozen=True)
class PositionsNode:
    """
    读取所选单元的持仓，保留原归属。
    """

    kind: Literal["positions"]
    unit_ids: tuple[str, ...]


@dataclass(frozen=True)
class Comparison:
    """
    一项数值的阈值或闭区间要求；仅 between 使用上限且包含两个端点。
    """

    operator: Annotated[Literal["eq", "ne", "gt", "ge", "lt", "le", "between"], Field(description="比较运算符")]
    threshold: Annotated[float, Field(description="阈值，或闭区间下限；单位与对应输出一致")]
    upper: Annotated[float | None, Field(description="闭区间上限；其他运算符必须为空")] = None


@dataclass(frozen=True)
class FormulaCondition:
    """
    同一公式的各个选定输出分别比较，合并为一个条件结果；任一输出不可计算则整个条件不可计算。
    """

    use: Annotated[FormulaUse, Field(description="共用参数与输入的公式引用")]
    comparisons: Annotated[dict[str, Comparison], Field(description="输出名到比较规则，名称必须与引用的输出完全一致")]
    combine: Annotated[Literal["all", "any"], Field(description="所选输出全部或任一满足；独立于节点条件组合")]
    kind: Literal["formula"] = "formula"


@dataclass(frozen=True)
class ScalarCondition:
    """
    对本路径最近一次排序的原分数或原名次作数值判断。
    """

    value: Annotated[Literal["score", "rank"], Field(description="本路径可用的排序得分或名次")]
    comparison: Annotated[Comparison, Field(description="对得分或名次的比较规则")]
    kind: Literal["scalar"] = "scalar"


type Condition = Annotated[FormulaCondition | ScalarCondition, Field(discriminator="kind")]


@dataclass(frozen=True)
class FilterNode:
    """
    筛选保留输入顺序与原排序依据。
    """

    kind: Literal["filter"]
    conditions: tuple[Condition, ...]
    combine: Literal["all", "any"]


@dataclass(frozen=True)
class SetNode:
    """
    集合运算；差集明确主输入节点。
    """

    kind: Literal["set"]
    operation: Literal["union", "intersection", "difference"]
    primary_node_id: str | None


@dataclass(frozen=True)
class SortTerm:
    """
    排序因子、方向和非负权重；权重为零不触发计算。
    """

    use: FormulaUse
    direction: Literal["ascending", "descending"]
    weight: float


@dataclass(frozen=True)
class SortNode:
    """
    单项、逐条件或当前完整集合归一化加权。
    """

    kind: Literal["sort"]
    method: Literal["single", "lexicographic", "weighted"]
    terms: tuple[SortTerm, ...]


@dataclass(frozen=True)
class TakeNode:
    """
    按当前顺序取前 count 项。
    """

    kind: Literal["take"]
    count: int


@dataclass(frozen=True)
class Pricing:
    """
    盘口档位 1 至 5、确定价格或参考量偏移；5 表示加 5%，不叠加滑点。
    参考价百分比偏移按 0.01 元四舍五入后再校验涨跌停边界。
    """

    mode: Literal["bid", "ask", "fixed", "previous_close", "open", "upper_limit", "lower_limit"]
    rank: int | None = None
    price: Decimal | None = None
    offset_pct: Decimal = Decimal(0)


@dataclass(frozen=True)
class TradeRule:
    """
    主节点确定优先级、确认方式、定价和允许时段，卖出不改变持仓归属。
    """

    priority: int
    pricing: Pricing
    confirmation: Literal["manual", "auto"] = "manual"
    opening_auction: bool = False
    closing_auction: bool = False
    pre_submit: bool = False


@dataclass(frozen=True)
class BuyNode:
    """
    终止候选路径，引用唯一交易单元。
    """

    kind: Literal["buy"]
    unit_id: str
    rule: TradeRule


@dataclass(frozen=True)
class SellNode:
    """
    终止持仓路径，意图沿用原单元。
    """

    kind: Literal["sell"]
    rule: TradeRule


type NodeConfig = (
    TriggerNode | SourceNode | PositionsNode | FilterNode | SetNode | SortNode | TakeNode | BuyNode | SellNode
)


@dataclass(frozen=True)
class Node:
    """
    稳定节点标识、画布坐标及配置；坐标不决定优先级。
    """

    node_id: str
    x: float
    y: float
    enabled: bool
    config: NodeConfig


@dataclass(frozen=True)
class Edge:
    """
    有向依赖边，两端均为本图节点标识。
    """

    edge_id: str
    source_node_id: str
    target_node_id: str
    kind: Literal["launch", "data"]


@dataclass(frozen=True)
class Graph:
    """
    整图一次保存；显式触发节点通过启动连线选择本轮起点，后续只沿数据连线推进。
    """

    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    __pydantic_config__ = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class TriggerScope:
    """
    一个触发入口可实际推进的节点范围；包含入口节点本身及其可达数据节点。
    """

    trigger_id: str
    node_ids: tuple[str, ...]


@dataclass(frozen=True)
class GraphSummary:
    """
    保存校验得到的入口范围和未连接入口的完整配置子图。
    """

    triggers: tuple[TriggerScope, ...]
    unscoped_node_ids: tuple[str, ...]


@dataclass(frozen=True)
class TriggerControl:
    """
    一个触发入口的控制状态；本阶段入口提交授权固定为否。
    """

    trigger_id: str
    name: str
    paused: bool
    authorized: bool


@dataclass(frozen=True)
class Workflow:
    """
    当前保存身份及控制状态；暂停、授权和归档分别表达。
    """

    workflow_id: str
    name: str
    revision_id: str
    paused: bool
    authorized: bool
    archived: bool
    triggers: tuple[TriggerControl, ...] = ()


@dataclass(frozen=True)
class Revision:
    """
    保存后的整图依据；轮次固定此身份。
    """

    workflow_id: str
    revision_id: str
    graph: Graph
    __pydantic_config__ = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Run:
    """
    同入口重复命令返回原 run_id；轮次固定原修订、入口范围、接纳时刻和期限策略。
    """

    run_id: str
    workflow_id: str
    revision_id: str
    trigger_id: str
    trigger_key: str
    started_at: datetime
    deadline: datetime
    ended_at: datetime | None
    status: Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"]
    scope_node_ids: tuple[str, ...]
    run_seconds: int
    result_seconds: int
    plan_seconds: int


@dataclass(frozen=True)
class NodeResult:
    """
    succeeded/partial 可消费有效成员；partial 另保留不可计算成员供下游判断未知归属。
    成员另按 result_id 分页；全部不可计算时不得作为合法空集消费。
    """

    result_id: str
    run_id: str
    node_id: str
    status: Literal[
        "waiting",
        "running",
        "succeeded",
        "partial",
        "disabled",
        "read_failed",
        "not_computable",
        "blocked",
        "timed_out",
        "expired",
        "interrupted",
        "failed",
        "not_participating",
    ]
    total: int
    deadline: datetime
    inputs: tuple[Stamp, ...]
    snapshot_ids: tuple[str, ...]
    problem: Problem | None
    rejected_total: Annotated[int, Field(description="未通过筛选的成员数，仅供分页核对，不属于输出集合")] = 0
    skipped_total: Annotated[int, Field(description="不可计算的成员数，保留原因，不作为筛选不通过或交易意图")] = 0
    submission_problem: Annotated[Problem | None, Field(description="计算后交接批次受阻的原因")] = None


@dataclass(frozen=True)
class Member:
    """
    节点历史成员；保存来源、选定快照输出、条件结果和原名次，不重新抓行情。
    """

    subject: Subject
    source_ids: tuple[str, ...]
    outputs: Annotated[
        dict[str, dict[str, float]],
        Field(description="按公式快照身份及输出名称保存数值，不按当前公式重算"),
    ]
    conditions: tuple[bool, ...]
    score: float | None
    rank: int | None
    sort_node_id: str | None
    shares: int | None
    problem: Annotated[Problem | None, Field(description="成员不可计算的原始原因；为空表示有效计算成员")] = None
    name: Annotated[str | None, Field(description="证券名称快照；未知时为空")] = None


class WorkflowGate(Protocol):
    """
    P04 供 P06 在发送前同一事务重验图、轮次、授权与依据期限；拒绝抛 Rejected。
    """

    def require_submission(self, tx: Connection, workflow_id: str, run_id: str, now: datetime) -> None: ...
