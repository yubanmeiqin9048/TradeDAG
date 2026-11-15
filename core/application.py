"""
统一同步核心入口，持久接收请求并串行驱动最小闭环。
"""

from collections import deque
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from threading import Lock, RLock
from uuid import uuid4

from contracts.common import Clock, Deadline, RunContext, Side, operation_budget
from contracts.configuration import ConfigurationSnapshot, PoolConfiguration
from contracts.core import (
    OperationAction,
    OperationRequest,
    OperationTrigger,
    OrderState,
    QueryObservation,
    TaskProgress,
    TaskStatus,
)
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.pools import Pools, PoolView
from contracts.portfolio import Ledger
from contracts.recovery import (
    AccountQueryScope,
    ExternalReconciliation,
    ManualReconciliation,
    ReconciliationAudit,
    RecoveryState,
    ResumeRequest,
)
from contracts.storage import CommitOutcome, Storage
from contracts.terminal import LateEvidence, QueryResult
from core.reconciliation import validate_query
from core.recovery import prepare_recovery
from core.workflow import Workflow

BEIJING = timezone(timedelta(hours=8))


class Application:
    """
    构造不查询来源、不启动线程；调用方显式驱动 run_next 和 reconcile。
    """

    def __init__(
        self,
        storage: Storage,
        clock: Clock,
        workflow: Workflow,
        *,
        pools: Pools | None = None,
        timeout_seconds: float = 5,
    ) -> None:
        self._storage = storage
        self._clock = clock
        self._workflow = workflow
        self._pools = pools
        self._pending: deque[str] = deque()
        self._lock = RLock()
        self._execution = RLock()
        self._admission = Lock()
        self._stopped = False
        self._deadlines: dict[str, Deadline] = {}
        self._timeout_seconds = timeout_seconds

    def stop_accepting(self) -> None:
        """
        不等待正在执行的核心锁；与发送共用 gate，先封住新请求和后续放行。
        """
        with self._admission:
            self._stopped = True
            self._workflow.stop()

    def _check_accepting(self) -> None:
        with self._admission:
            if self._stopped:
                raise ContractViolation("核心已停止接收新请求。")

    def interrupt_pending(self) -> None:
        """
        原子可靠中断尚未执行队列；失败保留内存队列供关闭重试。
        """
        with self._lock, self._storage.transaction() as transaction:
            for request_id in self._pending:
                task = transaction.get_task(request_id)
                assert task is not None
                transaction.put_task(replace(task, status=TaskStatus.BLOCKED, message="停止已中断排队任务，不补跑。"))
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("排队中断未可靠保存，关闭须继续托管。")
            self._pending.clear()
            self._deadlines.clear()

    def wait_idle(self, deadline: Deadline) -> bool:
        """
        等待所有同步核心业务调用，人工查询也包含在总截止内。
        """
        if not self._execution.acquire(timeout=deadline.remaining(self._clock)):
            return False
        self._execution.release()
        return True

    def save_pool(self, pool_id: str, configuration: PoolConfiguration) -> ConfigurationSnapshot:
        """
        校验完成后短事务激活新版本；已接收任务保留原不可变快照。
        """
        if self._pools is None:
            raise ContractViolation("股池能力未配置。")
        self._pools.validate(configuration)
        with self._lock, self._storage.transaction() as transaction:
            with self._admission:
                if self._stopped:
                    raise ContractViolation("核心已停止接收新请求。")
            try:
                previous = transaction.get_configuration(pool_id)
            except KeyError:
                previous = None
            snapshot = ConfigurationSnapshot(
                str(uuid4()),
                previous.version + 1 if previous else 1,
                pool_id,
                configuration.source,
                configuration.buying.budget_yuan if configuration.buying else Decimal(0),
                configuration.factors,
                previous.authorization_generation if previous else 0,
                previous.trading_enabled if previous else False,
                configuration,
            )
            transaction.put_configuration(snapshot)
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("股池配置提交失败或无法确认，请查询有效版本。")
            return snapshot

    def get_pool(self, pool_id: str) -> PoolView:
        """
        查询本次北京自然日，不回退到最近成功日期。
        """
        with self._storage.transaction() as transaction:
            return PoolView(
                transaction.get_configuration(pool_id),
                transaction.get_pool_day(pool_id, self._clock.now().astimezone(BEIJING).date()),
            )

    def submit(self, request: OperationRequest) -> TaskProgress:
        """
        原子接收请求与快照；重复请求返回原进度，不加入发送队列。
        """
        deadline = Deadline(self._clock.monotonic() + self._timeout_seconds)
        self._check_accepting()
        with self._lock, self._storage.transaction() as transaction:
            with self._admission:
                if self._stopped:
                    raise ContractViolation("核心已停止接收新请求。")
            if request.action not in (
                OperationAction.BUY,
                OperationAction.PULL_CANDIDATES,
                OperationAction.SCREEN_CANDIDATES,
                OperationAction.SELL,
                OperationAction.SELL_RESUME,
            ):
                raise ContractViolation("action：不支持的核心动作。")
            previous = transaction.get_task(request.request_id)
            if previous is not None:
                if previous.request != request:
                    raise RequestConflict("请求标识已用于其他股池或动作，请使用新请求。")
                return previous
            snapshot = transaction.get_configuration(request.pool_id)
            if request.action == OperationAction.SELL_RESUME:
                originals = tuple(
                    order
                    for saved in self._storage.tasks()
                    for order in saved.orders
                    if order.order_id == request.resume_order_id
                )
                if len(originals) != 1:
                    raise RequestConflict("人工卖出恢复必须指定已有原卖单。")
                original = originals[0]
                if (
                    request.trigger != OperationTrigger.MANUAL
                    or original.side != Side.SELL
                    or original.state not in (OrderState.REJECTED, OrderState.CANCELLED_REMAINING)
                    or original.plan.context.pool_id != request.pool_id
                    or original.plan.security != request.security
                ):
                    raise ContractViolation("仅可人工恢复具体已拒绝或已撤余量的原卖单。")
                ledger = transaction.get_ledger()
                if any(
                    (pause.security is None or pause.security == request.security) and not pause.sell_only
                    for pause in ledger.pauses
                ):
                    raise ContractViolation("账户或证券暂停未解除，不能恢复卖出。")
            context = RunContext(
                request.request_id,
                str(uuid4()),
                request.pool_id,
                self._clock.now().astimezone(BEIJING).date(),
                snapshot.version,
                snapshot.snapshot_id,
            )
            task = TaskProgress(request, context, snapshot, TaskStatus.QUEUED)
            transaction.put_task(task)
            if request.action == OperationAction.SELL_RESUME:
                transaction.put_ledger(
                    replace(
                        ledger,
                        pauses=tuple(
                            pause
                            for pause in ledger.pauses
                            if not (
                                pause.sell_only
                                and pause.pool_id == request.pool_id
                                and pause.security == request.security
                            )
                        ),
                    )
                )
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("请求提交失败或无法确认，请核对本地记录。")
            self._pending.append(request.request_id)
            self._deadlines[request.request_id] = deadline
            return task

    def sell_resume(self, request_id: str, order_id: str) -> TaskProgress:
        """
        人工按原拒绝或已撤余量卖单接收恢复请求；随后重新检查当前条件和剩余份额。
        """
        with self._lock:
            original = next(
                (order for task in self._storage.tasks() for order in task.orders if order.order_id == order_id), None
            )
            if original is None:
                raise RequestConflict("原卖单不存在。")
            return self.submit(
                OperationRequest(
                    request_id,
                    original.plan.context.pool_id,
                    OperationAction.SELL_RESUME,
                    OperationTrigger.MANUAL,
                    original.plan.security,
                    order_id,
                )
            )

    def run_next(self) -> TaskProgress | None:
        """
        推进本实例可靠接收的一个任务；重建实例不自动补跑旧任务。
        """
        with self._execution:
            with self._lock:
                if not self._pending:
                    return None
                request_id = self._pending.popleft()
                task = self._storage.get_task(request_id)
                assert task is not None
                deadline = self._deadlines.pop(request_id)
            if self._stopped or deadline.remaining(self._clock) <= 0:
                with self._storage.transaction() as transaction:
                    task = replace(task, status=TaskStatus.BLOCKED, message="排队预算已到期或核心停止，未执行。")
                    transaction.put_task(task)
                    if transaction.commit() != CommitOutcome.COMMITTED:
                        raise StorageUnavailable("任务中断保存失败，须从可靠记录恢复。")
                return task
            with operation_budget(deadline):
                return self._run(task)

    def _run(self, task: TaskProgress) -> TaskProgress:
        if task.request.action in (OperationAction.SELL, OperationAction.SELL_RESUME):
            return self._workflow.sell(task)
        if task.request.action == OperationAction.PULL_CANDIDATES:
            if self._pools is None:
                raise ContractViolation("股池能力未配置。")
            return self._workflow.pull_candidates(task, self._pools)
        return self._workflow.execute(
            task,
            published=self._pools is not None or task.request.action == OperationAction.SCREEN_CANDIDATES,
            screening_only=task.request.action == OperationAction.SCREEN_CANDIDATES,
        )

    def get_progress(self, request_id: str) -> TaskProgress | None:
        """
        仅返回可靠存储中已有的任务事实。
        """
        return self._storage.get_task(request_id)

    def get_ledger(self) -> Ledger:
        """
        返回已提交账本，不暴露事务或实现细节。
        """
        return self._storage.get_ledger()

    def prepare_recovery(self) -> RecoveryState:
        """
        显式关闭双侧自动授权并中断旧队列，构造不修改可靠记录。
        """
        with self._execution, self._lock:
            state = prepare_recovery(self._storage, self._clock, self._workflow.account_id)
            self._pending.clear()
            self._deadlines.clear()
            return state

    def get_recovery(self) -> RecoveryState:
        """
        返回可靠恢复事实与核对审计。
        """
        return self._storage.get_recovery()

    def query_account(self, scope: AccountQueryScope) -> RecoveryState:
        """
        经同一串行核心观察完整账户，固定外部首次边界。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            return self._workflow.recovery().query_account(scope)

    def reconcile_external(self, request: ExternalReconciliation) -> ReconciliationAudit:
        """
        人工确认外部逐笔归属，成功与失败均持久审计。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            return self._workflow.recovery().reconcile_external(request)

    def reconcile_manual(self, request: ManualReconciliation) -> ReconciliationAudit:
        """
        核对原委托终态与实际逐笔，不重发且与正常查询共用核算。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            return self._workflow.recovery().reconcile_manual(request)

    def resume(self, request: ResumeRequest) -> ReconciliationAudit:
        """
        单独解除明确范围暂停，不发送且不开自动授权。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            return self._workflow.recovery().resume(request)

    def reconcile(self, request_id: str) -> TaskProgress:
        """
        串行查询既有委托并核算，绝不补发。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            task = self._storage.get_task(request_id)
            if task is None:
                raise RequestConflict("请求不存在，请先确认请求标识。")
            return self._workflow.reconcile(task)

    def query(self, request_id: str) -> TaskProgress:
        """
        经同一串行核心及同一账户终端查询，不建立第二条证据来源。
        """
        return self.reconcile(request_id)

    def cancel(self, request_id: str, order_id: str, action_id: str) -> TaskProgress:
        """
        串行请求一次原单撤单；重复动作返回可靠事实，不能重发。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            task = self._storage.get_task(request_id)
            if task is None:
                raise RequestConflict("请求不存在，请先确认请求标识。")
            return self._workflow.cancel(task, order_id, action_id)

    def save_late_evidence(self, request_id: str, evidence: LateEvidence) -> TaskProgress | RecoveryState:
        """
        托管入口只可靠保存原证据；不自动发送或把迟到证据直接算作成交。
        """
        with self._execution:
            if self._storage.get_task(request_id) is None:
                with self._storage.transaction() as transaction:
                    state = transaction.get_recovery()
                    original = next(
                        (item for item in state.observations if item.request.request_id == request_id),
                        None,
                    )
                    if (
                        original is None
                        or evidence.operation != "query"
                        or evidence.request_id != request_id
                        or not isinstance(evidence.evidence, QueryResult)
                    ):
                        raise RequestConflict("迟到证据未绑定已保存原查询。")
                    valid = validate_query(
                        evidence.evidence,
                        original.request,
                        self._workflow.account_id,
                        self._clock.now(),
                    )
                    observation = QueryObservation(
                        original.request,
                        self._clock.now(),
                        evidence.evidence,
                        "迟到原查询证据已重验，不能用作新鲜查询或继续发送。" if valid else "迟到原查询证据有效性不足。",
                    )
                    if any(
                        item.request == observation.request
                        and item.result == observation.result
                        and item.error.startswith("迟到")
                        for item in state.observations
                    ):
                        return state
                    state = replace(state, observations=(*state.observations, observation))
                    transaction.put_recovery(state)
                    if transaction.commit() != CommitOutcome.COMMITTED:
                        raise StorageUnavailable("迟到查询证据保存未可靠确认。")
                    return state
            return self._workflow.save_late_evidence(request_id, evidence)
