from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config

from .common import PositionKey, Problem, Security, Side
from .execution import Plan
from .watchlists import WatchlistDiff
from .workflows import (
    EntryEventKind,
    Member,
    NodeResult,
    OrderEventFacts,
    OrderScope,
    TradeAction,
    UnitRiskAction,
    UnitRiskEventFacts,
    WatchlistEventFacts,
)

type DryRunSourceKind = Literal["draft", "revision"]
type DryRunStatus = Literal["succeeded", "partial", "failed"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunEventSample:
    """
    供事件入口试运行使用的单个事件样本；可来自历史真实记录或用户手填并显式标识。
    """

    sample_id: Annotated[str, Field(description="样本稳定标识；真实记录对应原事件或成交标识，手填样本为 manual")]
    event_type: Annotated[
        EntryEventKind, Field(description="事件类型：watchlist_event、order_event 或 unit_risk_event")
    ]
    event_time: Annotated[datetime, Field(description="原始事件发生时刻")]
    manual: Annotated[bool, Field(description="是否为手填样本；真实记录为 False，手动样本为 True")] = False
    label: Annotated[str, Field(description="供界面下拉列表展示的简洁摘要")] = ""
    watchlist_event: Annotated[
        WatchlistEventFacts | None,
        Field(description="股票池变化事件样本事实；其他事件为空"),
    ] = None
    order_event: Annotated[
        OrderEventFacts | None,
        Field(description="委托成交或终结事件样本事实；其他事件为空"),
    ] = None
    unit_risk_event: Annotated[
        UnitRiskEventFacts | None,
        Field(description="单元风控变化事件样本事实；其他事件为空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class EventSamplesResponse:
    """
    指定事件入口近期匹配的真实事件样本列表，按事件发生时刻倒序排列。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    entry_id: Annotated[str, Field(description="目标事件入口标识")]
    event_type: Annotated[EntryEventKind, Field(description="事件入口类型")]
    samples: Annotated[
        tuple[DryRunEventSample, ...], Field(description="近期匹配的真实事件样本，默认第一条为最近匹配记录")
    ] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunPortMembers:
    """
    试运行单个节点单个输出端口上的交付成员与不可计算跳过成员明细。
    """

    port_id: Annotated[str, Field(description="输出端口稳定身份；终结执行节点为空字符串")]
    members: Annotated[tuple[Member, ...], Field(description="本端口交付的有效成员")] = ()
    skipped: Annotated[tuple[Member, ...], Field(description="本端口随带保留的不可计算或被拦截成员")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunPreviewSkip:
    """
    试运行交易规划中被跳过意图的完整说明，不写入正式交易决策表。
    """

    intent_id: Annotated[str, Field(description="试运行批次内临时意图标识")]
    node_id: Annotated[str, Field(description="来源交易节点标识")]
    position: Annotated[PositionKey, Field(description="对应交易单元与证券")]
    action: Annotated[TradeAction, Field(description="交易节点原始操作")]
    reason: Annotated[str, Field(description="未生成预览计划的原因")]
    blocking_plan_id: Annotated[str | None, Field(description="阻挡该意图的正式未发计划标识")] = None
    blocking_order_id: Annotated[str | None, Field(description="阻挡该意图的正式在途原单标识")] = None
    conflicting_intent_ids: Annotated[tuple[str, ...], Field(description="同批冲突涉及的来源意图标识")] = ()
    conflicting_node_ids: Annotated[tuple[str, ...], Field(description="同批冲突涉及的来源交易节点标识")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunPreviewCancel:
    """
    试运行撤单节点匹配到的待撤在途委托预览；绝不向终端发送真实撤单请求。
    """

    node_id: Annotated[str, Field(description="来源撤单节点标识")]
    scope: Annotated[OrderScope, Field(description="撤单作用范围：current_workflow 或 unit_managed")]
    order_id: Annotated[str, Field(description="匹配到的正式在途原单标识")]
    unit_id: Annotated[str, Field(description="所属交易单元标识")]
    security: Annotated[Security, Field(description="委托标的证券")]
    side: Annotated[Side, Field(description="委托买卖方向")]
    limit_price: Annotated[Decimal, Field(description="委托限价（元/股）")]
    shares: Annotated[int, Field(description="申报股数")]
    filled_shares: Annotated[int, Field(description="已成交股数")]
    remaining_shares: Annotated[int, Field(description="待撤余量股数")]
    order_status: Annotated[str, Field(description="原单当前状态摘要")]
    message: Annotated[str, Field(description="试运行预览撤单说明")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunEntryReport:
    """
    单个入口一次试运行的完整预览报告；与正式画布结果视图共用 NodeResult 结构，不写入正式运行历史。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    source_kind: Annotated[DryRunSourceKind, Field(description="试运行来源：draft 草稿或 revision 正式修订")]
    session_id: Annotated[str, Field(description="所属编辑试运行会话标识")]
    entry_id: Annotated[str, Field(description="本次试运行的入口标识")]
    entry_name: Annotated[str, Field(description="本次试运行的入口展示名称")]
    target_node_id: Annotated[str | None, Field(description="局部试运行目标节点；整条入口试运行时为空")]
    covered_node_ids: Annotated[tuple[str, ...], Field(description="本次试运行实际参与计算的节点标识集合")]
    status: Annotated[DryRunStatus, Field(description="本次试运行结果状态")]
    fetched_at: Annotated[datetime, Field(description="本次试运行读取当前行情、持仓与交易事实的取数时刻")]
    event_time: Annotated[datetime | None, Field(description="事件入口所使用的原事件发生时刻；非事件入口为空")] = None
    event_sample_manual: Annotated[bool, Field(description="事件样本是否为用户手填样本")] = False
    event_sample_id: Annotated[str | None, Field(description="选用的事件样本标识")] = None
    event_sample_label: Annotated[str | None, Field(description="选用的事件样本摘要说明")] = None
    problem: Annotated[Problem | None, Field(description="试运行失败或部分阻断时的主原因")] = None
    node_results: Annotated[
        tuple[NodeResult, ...], Field(description="各参与节点的出口统计结果，供画布结果视图直接渲染")
    ] = ()
    port_members: Annotated[
        dict[str, tuple[DryRunPortMembers, ...]],
        Field(description="按节点标识索引的各输出端口交付与跳过成员明细"),
    ] = field(default_factory=dict)
    watchlist_diffs: Annotated[
        tuple[WatchlistDiff, ...],
        Field(description="本次试运行涉及的临时股票池变更差异（不影响正式股票池）"),
    ] = ()
    preview_plans: Annotated[
        tuple[Plan, ...],
        Field(description="本次试运行生成的预览交易计划（status 恒为 preview，不落盘、不预占）"),
    ] = ()
    preview_skips: Annotated[
        tuple[DryRunPreviewSkip, ...],
        Field(description="本次试运行交易规划中被跳过意图的原因明细"),
    ] = ()
    preview_cancels: Annotated[
        tuple[DryRunPreviewCancel, ...],
        Field(description="本次试运行撤单节点匹配到的预览撤单明细（不发送真实撤单）"),
    ] = ()
    preview_unit_risks: Annotated[
        tuple[UnitRiskAction, ...],
        Field(description="本次试运行单元控仓节点拟写入的约束与预计合成生效状态（不落盘）"),
    ] = ()
    ephemeral_state_updated: Annotated[
        bool,
        Field(description="本次试运行是否写回连续调试临时状态；全部入口预览时恒为 False"),
    ] = False


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunResponse:
    """
    工作流试运行统一响应；单入口返回 1 份报告，全部入口预览按入口分别返回独立报告。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    source_kind: Annotated[DryRunSourceKind, Field(description="试运行来源：draft 草稿或 revision 正式修订")]
    session_id: Annotated[str, Field(description="本次试运行使用的调试会话标识")]
    mode: Annotated[
        Literal["single", "all"], Field(description="执行模式：single 单入口连续调试，all 全部入口独立预览")
    ]
    fetched_at: Annotated[datetime, Field(description="本次试运行取数时刻")]
    reports: Annotated[tuple[DryRunEntryReport, ...], Field(description="按入口组织的试运行结果报告列表")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class DryRunResetResult:
    """
    重置试运行连续调试会话的结果确认。
    """

    workflow_id: Annotated[str, Field(description="所属工作流标识")]
    session_id: Annotated[str, Field(description="已重置的试运行会话标识")]
    cleared: Annotated[bool, Field(description="会话中此前是否存在待清理的临时状态")]
