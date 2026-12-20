"""
历史轮次运行追溯与按股搜索契约；仅基于冻结的原工作流修订、公式快照、持久化成员与交易依据回放，不触发外部行情重算。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config

from .common import Problem, Security
from .data import Stamp
from .execution import BookedFill, Order, Plan
from .formulas import FormulaSnapshot
from .ledger import TradingEnvironment
from .workflows import MemberTraceHop, PortResult, ResultStatus, SetStatSummary, TradeAction

type TraceDetailState = Literal["available", "pruned", "empty"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class TraceNodeSummary:
    """
    历史轮次中单个节点的冻结汇总：保留原修订节点名称、类型、各出口计数、命中占比、输入时点与集合统计分母。
    """

    node_id: Annotated[str, Field(description="节点稳定标识")]
    node_name: Annotated[str, Field(description="轮次冻结原修订中的节点展示名称")]
    node_kind: Annotated[str, Field(description="轮次冻结原修订中的节点类型")]
    result_id: Annotated[str, Field(description="对应节点结果标识")]
    status: Annotated[ResultStatus, Field(description="节点最终执行状态")]
    input_total: Annotated[int, Field(ge=0, description="进入本节点的全部输入成员总数")]
    total: Annotated[int, Field(ge=0, description="节点交付的有效成员总数")]
    skipped_total: Annotated[int, Field(ge=0, description="节点不可计算或跳过成员总数")]
    ports: Annotated[tuple[PortResult, ...], Field(description="全部输出端口（含未连接出口）的交付计数与命中占比")] = ()
    set_stats: Annotated[
        tuple[SetStatSummary, ...], Field(description="本节点求值固定的集合统计值、有效数、缺失数与分母")
    ] = ()
    inputs: Annotated[tuple[Stamp, ...], Field(description="节点使用的原始来源或行情输入依据时间戳")] = ()
    snapshot_ids: Annotated[tuple[str, ...], Field(description="节点引用的冻结公式快照标识列表")] = ()
    problem: Annotated[Problem | None, Field(description="节点自身执行失败或阻塞原因")] = None
    submission_problem: Annotated[Problem | None, Field(description="节点计算完成后交接交易批次受阻原因")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class TracePlanningSkip:
    """
    指定证券在某一交易单元下未形成计划的规划裁决记录；保留冲突来源或阻挡原单身份。
    """

    intent_id: Annotated[str, Field(description="被跳过的交易意图标识")]
    node_id: Annotated[str, Field(description="产生该意图的交易节点标识")]
    node_name: Annotated[str, Field(description="原修订中该交易节点的展示名称")]
    action: Annotated[TradeAction, Field(description="交易节点原始操作")]
    reason: Annotated[str, Field(description="未生成计划的业务裁决原因")]
    blocking_plan_id: Annotated[str | None, Field(description="阻挡本意图的已有未发送计划标识")] = None
    blocking_order_id: Annotated[str | None, Field(description="阻挡本意图的已有未决原单标识")] = None
    conflicting_intent_ids: Annotated[tuple[str, ...], Field(description="同批冲突裁决涉及的来源意图标识")] = ()
    conflicting_node_ids: Annotated[tuple[str, ...], Field(description="同批冲突裁决涉及的来源节点标识")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UnitTradeTrace:
    """
    单只证券在单个交易单元下与本轮关联的完整交易证据链：计划、跳过裁决、原单及成交。
    """

    unit_id: Annotated[str, Field(description="交易单元标识")]
    environment: Annotated[TradingEnvironment, Field(description="交易单元所属环境：live 实盘或 simulated 模拟")]
    plans: Annotated[tuple[Plan, ...], Field(description="本轮该单元针对该证券生成的固定或预览计划")] = ()
    skips: Annotated[tuple[TracePlanningSkip, ...], Field(description="本轮该单元针对该证券未生成计划的跳过原因")] = ()
    orders: Annotated[tuple[Order, ...], Field(description="由上述计划提交产生的本地原单（含已发未成交原单）")] = ()
    fills: Annotated[tuple[BookedFill, ...], Field(description="上述原单对应的已入账成交明细")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class StockTraceMatch:
    """
    按代码或名称命中的单只证券在本轮的完整跨分支轨迹与各交易单元交易结果。
    """

    security: Annotated[Security, Field(description="命中的证券身份与冻结简称")]
    visited_node_ids: Annotated[tuple[str, ...], Field(description="该证券实际经过的全部节点标识（覆盖多分支）")] = ()
    traversed_edge_ids: Annotated[tuple[str, ...], Field(description="该证券实际经过的全部数据连线标识")] = ()
    hops: Annotated[
        tuple[MemberTraceHop, ...], Field(description="按节点顺序排列的逐节点判断、排名、快照与处理依据")
    ] = ()
    units: Annotated[
        tuple[UnitTradeTrace, ...], Field(description="按交易单元分组的计划、跳过裁决、原单与成交记录")
    ] = ()
    protected: Annotated[bool, Field(description="该证券在本轮是否具备受长期保护的交易或撤单依据")] = False
    has_member_details: Annotated[bool, Field(description="该证券在本轮是否仍保留逐节点成员明细")] = False


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class RunStockTrace:
    """
    历史轮次的按股追溯响应：返回原修订冻结节点计数、公式快照、明细保留状态与命中证券的全部路径及交易依据。
    """

    run_id: Annotated[str, Field(description="轮次标识")]
    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    revision_id: Annotated[str, Field(description="轮次执行时冻结的原工作流修订标识")]
    entry_id: Annotated[str, Field(description="发起本轮的入口节点标识")]
    entry_name: Annotated[str, Field(description="原修订中该入口节点的展示名称")]
    run_status: Annotated[
        Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"],
        Field(description="轮次终态或运行状态"),
    ]
    started_at: Annotated[datetime, Field(description="轮次开始时刻")]
    ended_at: Annotated[datetime | None, Field(description="轮次结束时刻；运行中为空")]
    query: Annotated[str, Field(description="原始搜索词（证券代码或简称）")]
    detail_state: Annotated[
        TraceDetailState,
        Field(description="明细读取状态：available 已查到记录、pruned 普通明细已按保留期清理、empty 当轮未命中或为空"),
    ]
    details_pruned: Annotated[bool, Field(description="本轮非受保护的普通逐股中间明细是否已清理")] = False
    details_pruned_at: Annotated[datetime | None, Field(description="本轮普通明细完成清理的时刻")] = None
    node_counts: Annotated[
        tuple[TraceNodeSummary, ...], Field(description="原修订各节点计数、出口统计与集合统计分母")
    ] = ()
    formula_snapshots: Annotated[tuple[FormulaSnapshot, ...], Field(description="本轮引用的冻结公式快照列表")] = ()
    matches: Annotated[tuple[StockTraceMatch, ...], Field(description="命中搜索词的全部证券轨迹与分单元交易结果")] = ()
