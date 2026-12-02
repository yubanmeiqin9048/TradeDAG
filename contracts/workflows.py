"""
P04 工作流、修订、轮次及完整节点结果的稳定合同。配置关联不是 DAG 中的连线。
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from sqlite3 import Connection
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import EntryImpact, Problem, Subject
from .data import Stamp
from .formulas import FormulaUse

type BeijingTime = Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")]


@dataclass(frozen=True)
class ManualSchedule:
    """
    仅通过入口的立即运行命令启动。
    """

    mode: Annotated[Literal["manual"], Field(description="仅手动运行")]


@dataclass(frozen=True)
class DailySchedule:
    """
    每个交易日在指定的北京时间整秒启动。
    """

    mode: Annotated[Literal["daily"], Field(description="交易日指定时刻")]
    at: Annotated[BeijingTime, Field(description="北京时间，格式为 HH:MM:SS")]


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


type EntrySchedule = Annotated[ManualSchedule | DailySchedule | IntervalSchedule, Field(discriminator="mode")]


@dataclass(frozen=True)
class TriggerNode:
    """
    配置启动条件的入口，节点身份跨修订保持。
    """

    kind: Literal["trigger"]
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
    kind: Annotated[Literal["start", "data"], Field(description="启动连线或数据依赖")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Graph:
    """
    整图保存的节点与连接。启动和数据连接有各自的目标约束。
    """

    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]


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
class Entry:
    """
    当前修订中一个触发入口的名称及运行控制。
    """

    entry_id: Annotated[str, Field(description="跨修订保持的触发节点身份")]
    name: Annotated[str, Field(description="入口名称")]
    paused: Annotated[bool, Field(description="是否暂停接纳新轮")]
    authorized: Annotated[bool, Field(description="是否允许新轮提交")]


@dataclass(frozen=True)
class ScheduleSkip:
    """
    实际检查过的预定时刻及未接纳原因。
    """

    revision_id: Annotated[str, Field(description="检查时的工作流修订")]
    scheduled_at: Annotated[datetime, Field(description="发生跳过的北京时间格点")]
    checked_at: Annotated[datetime, Field(description="实际检查时间")]
    reason: Annotated[
        Literal["busy", "calendar_unknown", "check_elapsed", "rejected"],
        Field(description="入口忙、交易日未知、检查跨秒或接纳依据被拒绝"),
    ]
    current_run_id: Annotated[str | None, Field(description="当时占用入口的轮次")]
    detail: Annotated[str | None, Field(description="固定接纳依据失败的具体原因")] = None


@dataclass(frozen=True)
class UncheckedRange:
    """
    宿主两次检查之间实际未经调度的整秒区间，不推断逐次跳过。
    """

    start: Annotated[datetime, Field(description="第一个未经检查的整秒（含）")]
    end: Annotated[datetime, Field(description="检查恢复的边界（不含）")]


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
    last_unchecked: Annotated[UncheckedRange | None, Field(description="宿主最近未检查的时间范围，与具体轮次无关")]
    skip_count: Annotated[int, Field(description="实际记录的跳过总数")]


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
    同触发重复请求返回原 run_id。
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
