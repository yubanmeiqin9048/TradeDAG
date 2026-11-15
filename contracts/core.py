"""
同步显式驱动的核心入口与可查询进度，构造和提交不启动线程。
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from contracts.common import RunContext
from contracts.configuration import ConfigurationSnapshot, PoolConfiguration
from contracts.execution_rules import BuyPlan
from contracts.factors import ScreeningResult
from contracts.pools import CandidateBatch, PoolView
from contracts.portfolio import Ledger
from contracts.terminal import SendEvidence


class TaskStatus(StrEnum):
    """
    任务阶段独立于委托受理；待成交和待核对均保留预占。
    """

    QUEUED = "queued"
    PREPARED = "prepared"
    POSSIBLY_SENT = "possibly_sent"
    AWAITING_FILLS = "awaiting_fills"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    REVIEW_REQUIRED = "review_required"
    WAITING = "waiting"


class OperationAction(StrEnum):
    """
    候选拉取、独立筛选与买入共用接收、快照及串行队列；前两者不会发送委托。
    """

    BUY = "buy"
    PULL_CANDIDATES = "pull_candidates"
    SCREEN_CANDIDATES = "screen_candidates"


@dataclass(frozen=True)
class OperationRequest:
    """
    核心请求；同 request_id 必须保持相同股池和动作。
    """

    request_id: str
    pool_id: str
    action: OperationAction = OperationAction.BUY


@dataclass(frozen=True)
class TaskProgress:
    """
    可靠记录的任务身份和阶段证据；可能发送记录是持久核对约束。
    """

    request: OperationRequest
    context: RunContext
    snapshot: ConfigurationSnapshot
    status: TaskStatus
    batch: CandidateBatch | None = None
    screening: ScreeningResult | None = None
    plan: BuyPlan | None = None
    order_id: str | None = None
    send_evidence: SendEvidence | None = None
    message: str = ""


class Core(Protocol):
    """
    管理、CLI 与调度共用的请求及查询 seam，后续装配负责驱动工作。
    """

    def save_pool(self, pool_id: str, configuration: PoolConfiguration) -> ConfigurationSnapshot:
        """
        校验后原子激活新版本，失败保留当前配置及已接收任务快照。
        """
        ...

    def get_pool(self, pool_id: str) -> PoolView:
        """
        查询当前配置与本次北京自然日的候选、状态和原因。
        """
        ...

    def submit(self, request: OperationRequest) -> TaskProgress:
        """
        可靠接收并固定快照，相同请求返回原进度。
        """
        ...

    def run_next(self) -> TaskProgress | None:
        """
        串行推进一个已接收任务，无工作时返回空值。
        """
        ...

    def get_progress(self, request_id: str) -> TaskProgress | None:
        """
        查询可靠进度，未接收的请求返回空值。
        """
        ...

    def get_ledger(self) -> Ledger:
        """
        返回已提交的账本，不包含尚未确认提交的修改。
        """
        ...

    def reconcile(self, request_id: str) -> TaskProgress:
        """
        只查询和核算既有委托，不重新发送。
        """
        ...
