"""
同步显式驱动的核心入口与可查询进度，构造和提交不启动线程。
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from contracts.common import Deadline, RunContext, Security, Side
from contracts.configuration import ConfigurationSnapshot, PoolConfiguration
from contracts.errors import RequestConflict
from contracts.execution_rules import BuyItem, BuyPlan, SellItem, SellPlan
from contracts.factors import ScreeningResult
from contracts.market_rules import Board
from contracts.pools import CandidateBatch, PoolView
from contracts.portfolio import Ledger
from contracts.terminal import (
    AccountSnapshot,
    CancelRequest,
    ExternalOrderReference,
    LateEvidence,
    OrderEvidence,
    QueryRequest,
    QueryResult,
    SendEvidence,
)

if TYPE_CHECKING:
    from contracts.acceptance import AcceptanceRecord
    from contracts.management import (
        AutomationChange,
        AutomationPreview,
        AutomationSettings,
        CommandResult,
        ManagementState,
        TimeRecoveryRequest,
    )
    from contracts.recovery import (
        AccountQueryScope,
        ExternalReconciliation,
        ManualReconciliation,
        ReconciliationAudit,
        RecoveryCatchUp,
        RecoveryState,
        ResumeRequest,
    )
    from contracts.scheduler import ScheduledTrigger, ScheduleView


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
    PULL_AND_SCREEN = "pull_and_screen"
    SELL = "sell"
    SELL_RESUME = "sell_resume"
    STATUS_CHECK = "status_check"
    ORDER_QUERY = "order_query"
    ORDER_CANCEL = "order_cancel"
    ORDER_RETRY = "order_retry"
    POOL_POLL = "pool_poll"


class OperationTrigger(StrEnum):
    """
    人工一次请求与自动授权分开；两者均须复核当前配置、日期、暂停和授权代次。
    """

    MANUAL = "manual"
    AUTOMATIC = "automatic"


class OrderState(StrEnum):
    """
    原委托事实独立于任务执行阶段；缺失查询不抹除已受理或部分成交。
    """

    PENDING = "pending"
    SUBMITTING = "submitting"
    ACCEPTED = "accepted"
    PARTIAL = "partial"
    FILLED = "filled"
    CANCELLED_REMAINING = "cancelled_remaining"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class CancelState(StrEnum):
    """
    撤单动作认知状态；任何受理或回显均不改变原单余量。
    """

    UNKNOWN = "unknown"
    NOT_SENT = "not_sent"
    ECHO = "echo"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


@dataclass(frozen=True)
class CancelAction:
    """
    独立撤单身份及可能发送事实；receipt 仅表示动作回执，不表示原单终态。
    """

    request: CancelRequest
    possibly_sent_at: datetime
    receipt: SendEvidence | None = None
    state: CancelState = CancelState.UNKNOWN


@dataclass(frozen=True)
class QueryObservation:
    """
    原始本次查询及失败原因；失败核算后仍须可靠保留所观察的外部事实。
    """

    request: QueryRequest
    observed_at: datetime
    result: QueryResult | None
    error: str = ""


@dataclass(frozen=True)
class OperationRequest:
    """
    核心请求；同 request_id 必须保持相同股池和动作。
    """

    request_id: str
    pool_id: str
    action: OperationAction = OperationAction.BUY
    trigger: OperationTrigger = OperationTrigger.MANUAL
    security: Security | None = None
    resume_order_id: str | None = None
    target_id: str | None = None
    combination_id: str | None = None


@dataclass(frozen=True)
class OrderProgress:
    """
    每单身份与事实；可能发送时间不是成交或已发送证明，不能据空回执补发。
    """

    order_id: str
    plan: BuyPlan | SellPlan
    status: TaskStatus
    possibly_sent_at: datetime | None = None
    send_evidence: SendEvidence | None = None
    message: str = ""
    state: OrderState = OrderState.PENDING
    side: Side = Side.BUY
    order_evidence: OrderEvidence | None = None
    cancel_actions: tuple[CancelAction, ...] = ()
    board: Board | None = None
    reconciled_reference: ExternalOrderReference | None = None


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
    plan: BuyPlan | SellPlan | None = None
    order_id: str | None = None
    send_evidence: SendEvidence | None = None
    message: str = ""
    buy_items: tuple[BuyItem, ...] = ()
    orders: tuple[OrderProgress, ...] = ()
    queries: tuple[QueryObservation, ...] = ()
    late_evidence: tuple[LateEvidence, ...] = ()
    sell_items: tuple[SellItem, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None
    error_code: str | None = None
    running: bool = False
    account_snapshot: AccountSnapshot | None = None


def account_query_ids(task: TaskProgress) -> tuple[str, ...]:
    """
    账户准入查询的原动作身份由可靠操作及原计划唯一导出，不用空标识接收迟到证据。
    """
    rounds = (f"{task.context.operation_id}:prepare", *(f"{order.order_id}:recheck" for order in task.orders))
    return tuple(f"{round_id}:{part}" for round_id in rounds for part in ("account", "positions"))


def validate_task_facts(task: TaskProgress, previous: TaskProgress | None) -> None:
    """
    共享持久事实约束：执行身份、计划和已知证据不可改写或抹除。
    """
    if len({order.order_id for order in task.orders}) != len(task.orders) or len(
        {order.plan.plan_id for order in task.orders}
    ) != len(task.orders):
        raise RequestConflict("委托或计划身份重复。")
    if any(order.plan.context != task.context for order in task.orders):
        raise RequestConflict("委托计划与任务身份不一致。")
    if previous is None or not previous.orders:
        return
    if tuple((order.order_id, order.plan) for order in previous.orders) != tuple(
        (order.order_id, order.plan) for order in task.orders
    ):
        raise RequestConflict("已保存的委托身份及计划不可改写。")
    if previous.buy_items != task.buy_items:
        raise RequestConflict("已保存的整批买入计划与解释不可改写。")
    if previous.sell_items != task.sell_items:
        raise RequestConflict("已保存的卖出计划与解释不可改写。")
    for original, current in zip(previous.orders, task.orders, strict=True):
        if (
            original.possibly_sent_at is not None
            and original.possibly_sent_at != current.possibly_sent_at
            or original.send_evidence is not None
            and original.send_evidence != current.send_evidence
        ):
            raise RequestConflict("已保存的可能发送事实或已知发送证据不可抹除。")
        if original.side != current.side or len(current.cancel_actions) < len(original.cancel_actions):
            raise RequestConflict("已保存的委托方向及撤单事实不可抹除。")
        for old, new in zip(original.cancel_actions, current.cancel_actions, strict=False):
            if (
                old.request != new.request
                or old.possibly_sent_at != new.possibly_sent_at
                or (old.receipt is not None and old.receipt != new.receipt)
            ):
                raise RequestConflict("已保存的撤单身份、可能发送事实或回执不可改写。")
        if original.board != current.board:
            raise RequestConflict("原委托已确认板块不可改写。")
        if original.reconciled_reference is not None and original.reconciled_reference != current.reconciled_reference:
            raise RequestConflict("已人工核验的原委托引用不可改写。")
    if task.queries[: len(previous.queries)] != previous.queries or (
        task.late_evidence[: len(previous.late_evidence)] != previous.late_evidence
    ):
        raise RequestConflict("已保存的查询和迟到证据不可抹除。")


class Core(Protocol):
    """
    管理、CLI 与调度共用的请求及查询 seam，后续装配负责驱动工作。
    """

    def schedule_view(self) -> "ScheduleView":
        """
        返回同一核心的可靠未来计划依据，检测时间跳变。
        """
        ...

    def submit_triggers(self, triggers: tuple["ScheduledTrigger", ...]) -> tuple[TaskProgress, ...]:
        """
        可信调度专用整轮接收，不映射为 HTTP 客户端参数。
        """
        ...

    def get_management(self) -> "ManagementState":
        """
        返回已提交管理集合，不执行业务计算或外部请求。
        """
        ...

    def validate_factor_configuration(self, factor_id: str, parameters: tuple[tuple[str, Decimal], ...]) -> None:
        """
        按当前注册目录校验单个启用因子参数；预设保存前调用，失败抛出 ContractViolation。
        """
        ...

    def get_operation(self, operation_id: str) -> TaskProgress | None:
        """
        按可靠 operation_id 查询，与 request_id 明确区分。
        """
        ...

    def acceptance_evidence(self, record: "AcceptanceRecord") -> None:
        """
        经注入证据能力保存，不因离线通过开放生产。
        """
        ...

    def automation_settings(self) -> "AutomationSettings":
        """
        查询可靠的卖出频率与独立原单跟踪设置。
        """
        ...

    def automation_preview(
        self, side: str, pool_id: str | None = None, combination_id: str | None = None
    ) -> "AutomationPreview":
        """
        查询当前配置、持仓、代次及准入对应的确认范围与 blocker。
        """
        ...

    def automation_change(self, request: "AutomationChange") -> "CommandResult":
        """
        幂等保存双侧独立授权，关闭再开启不复活旧任务。
        """
        ...

    def save_automation_settings(self, settings: "AutomationSettings") -> "AutomationSettings":
        """
        可靠保存独立跟踪与频率，不改变双侧授权。
        """
        ...

    def recover_time(self, request: "TimeRecoveryRequest") -> "CommandResult":
        """
        重新核验当前日期、阶段与完整日历覆盖后只解除指定时间范围。
        """
        ...

    def catch_up(self, request: "RecoveryCatchUp") -> "ReconciliationAudit":
        """
        完整补核可信恢复副本与账户逐笔，成功仍须独立恢复范围。
        """
        ...

    def stop_accepting(self) -> None:
        """
        同步封住新请求和后续发送；返回不表示底层已退出。
        """
        ...

    def interrupt_pending(self) -> None:
        """
        可靠中断排队任务；保存失败时调用方继续持有资源并重试。
        """
        ...

    def wait_idle(self, deadline: Deadline) -> bool:
        """
        等待正在执行的同步核心调用退出，包含人工查询；不代替模块底层退出检查。
        """
        ...

    def save_pool(
        self, pool_id: str, configuration: PoolConfiguration, *, expected_version: int | None = None
    ) -> ConfigurationSnapshot:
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

    def query(self, request_id: str) -> TaskProgress:
        """
        查询并核算已接收任务的全部原单，保存当前与历史覆盖。
        """
        ...

    def cancel(self, request_id: str, order_id: str, action_id: str) -> TaskProgress:
        """
        可靠记录独立撤单动作后发送一次；同 action_id 不重复发送。
        """
        ...

    def sell_resume(self, request_id: str, order_id: str) -> TaskProgress:
        """
        人工针对原已拒绝或已撤余量卖单恢复，接收后重新检查条件与当前份额。
        """
        ...

    def save_late_evidence(self, request_id: str, evidence: LateEvidence) -> "TaskProgress | RecoveryState":
        """
        供生命周期托管者可靠保存迟到证据，不触发发送或自动核算。
        """
        ...

    def prepare_recovery(self) -> "RecoveryState":
        """
        显式恢复新格式未决事实、关闭双侧自动授权，不补跑旧请求。
        """
        ...

    def get_recovery(self) -> "RecoveryState":
        """
        返回持久边界、观察量、未决差异与核对审计，供管理转换。
        """
        ...

    def query_account(self, scope: "AccountQueryScope") -> "RecoveryState":
        """
        按已确认市场范围查询账户，固定首次外部边界。
        """
        ...

    def reconcile_manual(self, request: "ManualReconciliation") -> "ReconciliationAudit":
        """
        原单人工逐笔核对，同请求一致幂等，冲突及失败均不覆盖可靠事实。
        """
        ...

    def reconcile_external(self, request: "ExternalReconciliation") -> "ReconciliationAudit":
        """
        日常外部核对不形成股池份额，成功仍暂停至单独恢复。
        """
        ...

    def resume(self, request: "ResumeRequest") -> "ReconciliationAudit":
        """
        只解除明确范围，不发送委托且不开自动授权。
        """
        ...
