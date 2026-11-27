"""
P04 工作流、修订、轮次及完整节点结果的稳定合同。配置关联不是 DAG 中的连线。
"""

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from sqlite3 import Connection
from typing import Annotated, Literal, Protocol

from pydantic import Field

from .common import Problem, Subject
from .data import Stamp
from .formulas import FormulaUse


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
class Condition:
    """
    对公式、最近一次排序的原分数或原名次作数值判断。
    """

    value: FormulaUse | Literal["score", "rank"]
    operator: Literal["eq", "ne", "gt", "ge", "lt", "le", "between"]
    threshold: float
    upper: float | None = None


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


type NodeConfig = SourceNode | PositionsNode | FilterNode | SetNode | SortNode | TakeNode | BuyNode | SellNode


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


@dataclass(frozen=True)
class Window:
    """
    北京时间左闭右开窗口。
    """

    start: time
    end: time


@dataclass(frozen=True)
class Graph:
    """
    整图一次保存，整轮、实时结果和未发计划的最长时长分别以秒计。
    """

    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    windows: tuple[Window, ...] = ()
    interval_seconds: int | None = None
    daily_times: tuple[time, ...] = ()
    run_seconds: int = 300
    result_seconds: int = 60
    plan_seconds: int = 60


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


@dataclass(frozen=True)
class Revision:
    """
    保存后的整图依据；轮次固定此身份。
    """

    workflow_id: str
    revision_id: str
    graph: Graph


@dataclass(frozen=True)
class Run:
    """
    同触发重复请求返回原 run_id。
    """

    run_id: str
    workflow_id: str
    revision_id: str
    trigger_id: str
    started_at: datetime
    deadline: datetime
    ended_at: datetime | None
    status: Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"]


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
    ]
    total: int
    deadline: datetime
    inputs: tuple[Stamp, ...]
    snapshot_ids: tuple[str, ...]
    problem: Problem | None
    rejected_total: Annotated[int, Field(description="未通过筛选的成员数，仅供分页核对，不属于输出集合")] = 0
    skipped_total: Annotated[int, Field(description="不可计算的成员数，保留原因，不作为筛选不通过或交易意图")] = 0


@dataclass(frozen=True)
class Member:
    """
    节点历史成员；保存来源、选定快照输出、条件结果和原名次，不重新抓行情。
    """

    subject: Subject
    source_ids: tuple[str, ...]
    outputs: dict[str, float]
    conditions: tuple[bool, ...]
    score: float | None
    rank: int | None
    sort_node_id: str | None
    shares: int | None
    problem: Annotated[Problem | None, Field(description="成员不可计算的原始原因；为空表示有效计算成员")] = None


class WorkflowGate(Protocol):
    """
    P04 供 P06 在发送前同一事务重验图、轮次、授权与依据期限；拒绝抛 Rejected。
    """

    def require_submission(self, tx: Connection, workflow_id: str, run_id: str, now: datetime) -> None: ...
