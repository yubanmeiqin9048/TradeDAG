"""
新工作台共享的业务身份与命令查询数据；不引用旧股池或 Core。
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from contracts.common import Deadline
from contracts.workflow_graph import WorkflowGraph


class ConnectionState(StrEnum):
    """
    连接状态不等于账户为空或允许提交；异常原文不进入公开状态。
    """

    UNCONFIGURED = "unconfigured"
    AVAILABLE = "available"
    LIMITED = "limited"
    FAILED = "failed"


class ExternalResource(Protocol):
    """
    来源、行情和终端的生命周期边界；业务读取合同由对应适配模块扩展。
    """

    def status(self) -> ConnectionState:
        """
        读取本地状态，不发起网络、SDK 或终端操作。
        """
        ...

    def close(self, deadline: Deadline) -> bool:
        """
        停止接收新工作，只有实际在途全部退出才返回 True；超时不代表退出。
        """
        ...


@dataclass(frozen=True)
class ExternalServices:
    """
    显式注入独立来源、行情和终端资源；None 表示未配置，不构造真实连接。
    """

    source: ExternalResource | None = None
    market: ExternalResource | None = None
    terminal: ExternalResource | None = None


@dataclass(frozen=True)
class WorkflowRevisionIdentity:
    """
    修订在同一工作流内从 1 递增；轮次固定此身份。
    """

    workflow_id: UUID
    revision: int


@dataclass(frozen=True)
class RunIdentity:
    """
    触发请求在同图内唯一；明确重跑生成新触发与轮次。
    """

    run_id: UUID
    trigger_id: UUID
    workflow: WorkflowRevisionIdentity


@dataclass(frozen=True)
class NodeResultIdentity:
    """
    节点稳定身份属于整图；结果只能由所属修订与轮次消费。
    """

    result_id: UUID
    node_id: UUID
    run: RunIdentity


@dataclass(frozen=True)
class FormulaIdentity:
    """
    当前公式只有稳定身份，不引入公式发布版本。
    """

    formula_id: UUID


@dataclass(frozen=True)
class TradingUnitIdentity:
    """
    现金与持仓归属独立于工作流。
    """

    unit_id: UUID


@dataclass(frozen=True)
class BatchIdentity:
    """
    同图同轮的成功交易路径归入一个批次。
    """

    batch_id: UUID
    run: RunIdentity


@dataclass(frozen=True)
class PlanIdentity:
    """
    固定计划保留批次、原交易单元和全部贡献节点结果。
    """

    plan_id: UUID
    batch: BatchIdentity
    unit: TradingUnitIdentity
    contributions: tuple[NodeResultIdentity, ...]


@dataclass(frozen=True)
class OriginalOrderIdentity:
    """
    本地原单在发送前生成，后续事实始终引用原计划。
    """

    order_id: UUID
    plan: PlanIdentity


@dataclass(frozen=True)
class FillIdentity:
    """
    本地成交身份关联原单；外部成交证据的唯一性由执行职责校验。
    """

    fill_id: UUID
    order: OriginalOrderIdentity


class RevisionConflict(ValueError):
    """
    整图保存所依据修订已改变，调用方须重新载入。
    """

    def __init__(self, expected: int, current: int, fields: tuple[str, ...] = ("expected_revision",)) -> None:
        super().__init__("工作流已被修改，请重新载入后保存。")
        self.expected = expected
        self.current = current
        self.fields = fields


class Workflow(BaseModel):
    """
    已保存工作流的当前查询视图；新建从修订 1 开始，运行与提交授权分别表达。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: UUID = Field(description="稳定工作流身份")
    revision: int = Field(ge=1, description="当前整图修订号，从 1 开始")
    name: str = Field(description="用户命名")
    paused: bool = Field(default=True, description="是否暂停计算和未来触发")
    submission_enabled: bool = Field(default=False, description="是否允许提交新委托")
    graph: WorkflowGraph = Field(default_factory=WorkflowGraph, description="当前整图修订的节点与连线")
    archived: bool = Field(default=False, description="是否归档；归档仍保留身份和全部历史")
    copied_from: WorkflowRevisionIdentity | None = Field(default=None, description="复制时的原工作流修订身份")
    created_at: AwareDatetime = Field(description="首次创建时刻，带时区")
    updated_at: AwareDatetime = Field(description="最近保存时刻，带时区")


class WorkflowPage(BaseModel):
    """
    展示分页不限制后续业务计算使用的完整工作流集合。
    """

    items: list[Workflow] = Field(description="当前页工作流")
    total: int = Field(description="全部工作流数量")
    updated_at: datetime = Field(description="本次查询时刻，带时区")
