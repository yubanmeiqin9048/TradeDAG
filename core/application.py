"""
统一同步核心入口，持久接收请求并串行驱动最小闭环。
"""

from collections import deque
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal
from threading import Lock, RLock
from uuid import uuid4

from contracts.acceptance import AcceptanceRecord, ImplementationIdentity
from contracts.common import Clock, Deadline, RunContext, Side, operation_budget
from contracts.configuration import (
    CombinationRevision,
    ConfigurationRevision,
    ConfigurationSnapshot,
    FactorConfiguration,
    PoolConfiguration,
    configuration_for_combination,
)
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
from contracts.factors import FactorCatalog, FactorCatalogReader
from contracts.management import (
    AcceptanceRecords,
    AutomationChange,
    AutomationControl,
    AutomationPreview,
    AutomationSettings,
    CommandResult,
    ManagementState,
    OrderView,
    TimeRecoveryRequest,
)
from contracts.market import MarketCacheReader
from contracts.pools import Pools, PoolView
from contracts.portfolio import Ledger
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
from contracts.storage import CommitOutcome, Storage
from contracts.terminal import LateEvidence, QueryResult
from core.automation import AutomationService, authorization_after_save
from core.reconciliation import validate_query
from core.recovery import prepare_recovery
from core.time_safety import TimeSafety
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
        catalog: FactorCatalogReader | None = None,
        evidence: AcceptanceRecords | None = None,
        market_cache: MarketCacheReader | None = None,
        automation: AutomationControl | None = None,
        identities: tuple[ImplementationIdentity, ...] = (),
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
        self._catalog = catalog
        self._evidence = evidence
        self._market_cache = market_cache
        self._automation = automation or AutomationService(storage, clock, self._automation_ready)
        self._running: set[str] = set()
        self._identities = identities
        self._time_safety = TimeSafety(storage, clock, workflow.verify_time_recovery)
        workflow.bind_time_safety(self._time_safety)
        workflow.bind_calendar_cache(market_cache)
        if automation is None:
            assert isinstance(self._automation, AutomationService)
            self._automation.time_recovery = self._time_safety.recover

    def _automation_ready(self) -> bool:
        if self._workflow.automation_ready():
            return True
        summary = (
            self._evidence.public_availability(
                self._identities, self._workflow.account_id, self._clock.now().astimezone(BEIJING)
            )
            if self._evidence
            else ()
        )
        required = {"terminal:xiadan", "source:calendar", "source:quotes"}
        return required <= {group for group, available, _ in summary if available} and self._workflow.terminal_ready()

    def schedule_view(self) -> ScheduleView:
        """
        只返回可靠配置、持仓与设置，运行时钟跳变先持久暂停。
        """
        self._workflow.observe_calendar_conflicts()
        self._time_safety.check()
        with self._lock, self._storage.transaction() as transaction:
            pools = tuple(
                sorted(
                    transaction.configurations(),
                    key=lambda item: (item.configuration.processing_order if item.configuration else 0, item.pool_id),
                )
            )
            return ScheduleView(
                self._clock.now(),
                pools,
                tuple(
                    sorted({holding.pool_id for holding in transaction.get_ledger().holdings if holding.quantity > 0})
                ),
                transaction.get_recovery().authorization,
                transaction.get_scheduler(),
            )

    def submit_triggers(self, triggers: tuple[ScheduledTrigger, ...]) -> tuple[TaskProgress, ...]:
        """
        可信调度整轮与原身份同事务接收，可靠提交后才公布到唯一核心队列。
        """
        deadline = Deadline(self._clock.monotonic() + self._timeout_seconds)
        self._check_accepting()
        self._time_safety.check()
        with self._lock, self._storage.transaction() as transaction:
            self._check_accepting()
            scheduler = transaction.get_scheduler()
            recovery = transaction.get_recovery()
            tasks, accepted = [], []
            for trigger in triggers:
                request = trigger.request
                previous = transaction.get_task(request.request_id)
                if previous:
                    if previous.request != request:
                        raise RequestConflict("该请求已有不同股池或动作。")
                    tasks.append(previous)
                    continue
                if request.trigger != OperationTrigger.AUTOMATIC or request.action not in (
                    OperationAction.POOL_POLL,
                    OperationAction.SELL,
                    OperationAction.ORDER_QUERY,
                ):
                    raise ContractViolation("仅接收可信调度轮询、卖出或原单跟踪。")
                if request != OperationRequest(
                    request.request_id,
                    request.pool_id,
                    request.action,
                    OperationTrigger.AUTOMATIC,
                    combination_id=request.combination_id,
                ) or (request.combination_id is not None and request.action != OperationAction.POOL_POLL):
                    raise ContractViolation("调度请求不得附带人工目标或证券身份。")
                now = self._clock.now().astimezone(BEIJING)
                if trigger.epoch != scheduler.epoch or not 0 <= (now - trigger.scheduled_at).total_seconds() < 1:
                    continue
                if request.action == OperationAction.ORDER_QUERY:
                    if not scheduler.settings.order_tracking:
                        continue
                    snapshot = ConfigurationSnapshot(str(uuid4()), 0, "", "", Decimal(0), (), 0, False)
                else:
                    snapshot = transaction.get_configuration(request.pool_id)
                    if snapshot.version != trigger.configuration_version or scheduler.pauses:
                        continue
                    if request.action == OperationAction.POOL_POLL:
                        if request.combination_id is not None:
                            combination = snapshot.for_combination(request.combination_id)
                            if combination is None or trigger.generation != combination.polling_generation:
                                continue
                            snapshot = combination
                        elif snapshot.configuration and snapshot.configuration.combinations is not None:
                            continue
                    config = snapshot.configuration
                    if config is None:
                        continue
                    if request.action == OperationAction.POOL_POLL and (
                        not config.polling_enabled
                        or not config.polling_start <= now.strftime("%H:%M") < config.polling_end
                    ):
                        continue
                    side = (
                        recovery.authorization.sell
                        if request.action == OperationAction.SELL
                        else recovery.authorization.buy
                    )
                    generation = side.generation_for(snapshot.pool_id, snapshot.combination_id)
                    if request.action == OperationAction.SELL and generation != trigger.generation:
                        continue
                    snapshot = replace(
                        snapshot, trading_enabled=generation is not None, authorization_generation=generation or 0
                    )
                context = RunContext(
                    request.request_id,
                    str(uuid4()),
                    request.pool_id,
                    now.date(),
                    snapshot.version,
                    snapshot.snapshot_id,
                )
                task = TaskProgress(request, context, snapshot, TaskStatus.QUEUED, created_at=now, updated_at=now)
                transaction.put_task(task)
                tasks.append(task)
                accepted.append(trigger)
            if not accepted:
                return tuple(tasks)
            transaction.put_scheduler(replace(scheduler, admissions=(*scheduler.admissions, *accepted)))
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("调度整轮接收未可靠保存，旧轮次不补跑。")
            for trigger in accepted:
                self._pending.append(trigger.request.request_id)
                self._deadlines[trigger.request.request_id] = deadline
            return tuple(tasks)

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

    def save_pool(
        self, pool_id: str, configuration: PoolConfiguration, *, expected_version: int | None = None
    ) -> ConfigurationSnapshot:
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
            if expected_version is not None and expected_version != (previous.version if previous else 0):
                raise ContractViolation("股池配置已更新，请刷新后重新编辑。")
            if (
                previous is not None
                and previous.configuration is not None
                and previous.configuration.legacy_mapping_reason
                and not configuration.combinations
            ):
                raise ContractViolation("请明确保存外部策略、选股方案和轮询组合。", fields=("combinations",))
            version = max((item.version for item in transaction.configurations()), default=0) + 1
            revisions = []
            for item in configuration.combinations or ():
                effective = configuration_for_combination(configuration, item)
                selection = self._pools.selection_identity(effective)
                prior = previous.for_combination(item.combination_id) if previous else None
                generation = version
                if (
                    prior
                    and prior.configuration
                    and prior.source_id == item.source
                    and prior.selection == selection
                    and prior.configuration.polling_enabled == item.polling_enabled
                ):
                    generation = prior.polling_generation
                revisions.append(CombinationRevision(item.combination_id, selection, generation))
            snapshot = ConfigurationSnapshot(
                str(uuid4()),
                version,
                pool_id,
                configuration.source,
                configuration.buying.budget_yuan if configuration.buying else Decimal(0),
                configuration.factors,
                previous.authorization_generation if previous else 0,
                previous.trading_enabled if previous else False,
                configuration,
                self._clock.now(),
                (*previous.history, ConfigurationRevision(previous.version, previous.saved_at, previous.configuration))
                if previous
                else (),
                self._pools.selection_identity(configuration) if configuration.combinations is None else None,
                combination_revisions=tuple(revisions),
            )
            transaction.put_configuration(snapshot)
            if previous is not None:
                recovery = transaction.get_recovery()
                authorization = authorization_after_save(recovery.authorization, previous, snapshot)
                if authorization != recovery.authorization:
                    transaction.put_recovery(replace(recovery, authorization=authorization))
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("股池配置提交失败或无法确认，请查询有效版本。")
            return snapshot

    def get_operation(self, operation_id: str) -> TaskProgress | None:
        """
        使用持久 operation_id 检索，重开后仍可查原任务。
        """
        found = next((task for task in self._storage.tasks() if task.context.operation_id == operation_id), None)
        return replace(found, running=found.request.request_id in self._running) if found else None

    def get_management(self) -> ManagementState:
        """
        查询已提交的配置、原任务、原单和账本，由领域合同提供预算及份额投影。
        """
        self._workflow.observe_calendar_conflicts()
        self._time_safety.check()
        with self._lock, self._storage.transaction() as transaction:
            snapshots = tuple(
                sorted(
                    transaction.configurations(),
                    key=lambda item: (item.configuration.processing_order if item.configuration else 0, item.pool_id),
                )
            )
            ledger = transaction.get_ledger()
            recovery = transaction.get_recovery()
            time_pauses = tuple((item.scope, item.reason) for item in transaction.get_scheduler().pauses)
            tasks = tuple(
                replace(task, running=task.request.request_id in self._running) for task in self._storage.tasks()
            )
            today = self._clock.now().astimezone(BEIJING).date()
            pools = []
            for snapshot in snapshots:
                explicit = snapshot.configuration is not None and snapshot.configuration.combinations is not None
                day = None if explicit else transaction.get_pool_day(snapshot.pool_id, today, snapshot.source_id)
                if day is None and not explicit:
                    historical = tuple(
                        task.batch
                        for task in tasks
                        if task.context.pool_id == snapshot.pool_id
                        and task.snapshot.combination_id is None
                        and task.batch
                        and task.batch.source_id == snapshot.source_id
                        and task.batch.status.value == "valid"
                    )
                    if historical:
                        from contracts.pools import PoolDay

                        batch = historical[-1]
                        assert batch is not None
                        day = PoolDay(snapshot.pool_id, batch.trading_date, batch, batch)
                pools.append(PoolView(snapshot, day))
        observations = (*recovery.observations, *(observation for task in tasks for observation in task.queries))
        accounts = [task.account_snapshot for task in tasks if task.account_snapshot is not None]
        accounts.extend(
            replace(item.result.account, positions=item.result.positions)
            for item in observations
            if not item.error and item.result and item.result.account and item.result.complete
        )
        account = max(accounts, key=lambda item: item.completed_at, default=None)
        if account is not None and (
            not account.complete or not 0 <= (self._clock.now() - account.completed_at).total_seconds() <= 5
        ):
            account = None
        cache = self._market_cache.read_market_cache() if self._market_cache else None
        calendars = cache.calendars if cache else ()
        histories = cache.histories if cache else ()
        calendars = (
            *calendars,
            *(
                factor.calendar
                for task in tasks
                if task.screening
                for candidate in task.screening.candidates
                for factor in candidate.factors
                if factor.calendar
            ),
        )
        budgets, positions = self._workflow.public_finances(ledger, snapshots, account, calendars, today)
        orders = []
        for task in tasks:
            for order in task.orders:
                reference = order.reconciled_reference or (
                    order.send_evidence.reference if order.send_evidence else None
                )
                fills = tuple(
                    fill
                    for fill in ledger.fills
                    if fill.reference == reference and fill.security == order.plan.security and fill.side == order.side
                )
                buy_reserve = next((item for item in ledger.reservations if item.order_id == order.order_id), None)
                sell_reserve = next(
                    (item for item in ledger.sell_reservations if item.order_id == order.order_id), None
                )
                orders.append(
                    OrderView(
                        task,
                        order,
                        fills,
                        sum(fill.quantity for fill in fills),
                        sum((fill.amount for fill in fills), Decimal(0)),
                        sum((fill.fee for fill in fills if fill.fee is not None), Decimal(0)),
                        buy_reserve.remaining_quantity
                        if buy_reserve
                        else sell_reserve.remaining_quantity
                        if sell_reserve
                        else 0,
                        buy_reserve.principal if buy_reserve else Decimal(0),
                        buy_reserve.fee if buy_reserve else Decimal(0),
                    )
                )
        summary = (
            self._evidence.public_availability(
                self._identities, self._workflow.account_id, self._clock.now().astimezone(BEIJING)
            )
            if self._evidence
            else ()
        )
        return ManagementState(
            self._clock.now(),
            max((item.version for item in snapshots), default=0),
            tuple(pools),
            tasks,
            ledger,
            recovery,
            budgets,
            positions,
            tuple(orders),
            account,
            self._catalog.catalog() if self._catalog else FactorCatalog(),
            self._evidence.records() if self._evidence else (),
            self._workflow.terminal_capabilities(),
            calendars,
            histories,
            summary,
            next((available for group, available, _ in summary if group == "terminal:xiadan"), False),
            time_pauses,
        )

    def validate_factor_configuration(self, factor_id: str, parameters: tuple[tuple[str, Decimal], ...]) -> None:
        """
        仅校验目录中的因子与启用参数；不保存配置、不执行计算。
        """
        if self._catalog is None:
            raise ContractViolation("因子目录不可用，无法校验预设参数。")
        self._catalog.validate((FactorConfiguration(factor_id, True, parameters),))

    def acceptance_evidence(self, record: AcceptanceRecord) -> None:
        """
        只通过共享记录合同保存，独立准入仍由交易路径逐项判断。
        """
        if self._evidence is None:
            raise ContractViolation("验收记录写能力未装配。")
        self._evidence.save_record(record)

    def automation_settings(self) -> AutomationSettings:
        """
        查询可靠的独立原单跟踪及卖出频率。
        """
        return self._automation.settings()

    def automation_preview(
        self, side: str, pool_id: str | None = None, combination_id: str | None = None
    ) -> AutomationPreview:
        """
        预览绑定当前配置、持仓、暂停与独立验收，读取不授权。
        """
        self._workflow.observe_calendar_conflicts()
        self._time_safety.check()
        return self._automation.preview(side, pool_id, combination_id)

    def automation_change(self, request: AutomationChange) -> CommandResult:
        """
        与配置变更共用锁，幂等授权不复活旧代次。
        """
        with self._lock:
            self._check_accepting()
            return self._automation.change(request)

    def save_automation_settings(self, settings: AutomationSettings) -> AutomationSettings:
        """
        可靠保存独立跟踪设置，不改变双侧授权。
        """
        with self._lock:
            self._check_accepting()
            return self._automation.save_settings(settings)

    def recover_time(self, request: TimeRecoveryRequest) -> CommandResult:
        """
        由 #53 实际核验，不走普通暂停恢复绕过时间门禁。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution, self._lock:
            self._check_accepting()
            return self._automation.recover_time(request)

    def catch_up(self, request: RecoveryCatchUp) -> ReconciliationAudit:
        """
        经同一串行核心完整补核备份差异，核算后仍须独立恢复范围。
        """
        with operation_budget(Deadline(self._clock.monotonic() + self._timeout_seconds)), self._execution:
            self._check_accepting()
            return self._workflow.recovery().catch_up(request)

    def get_pool(self, pool_id: str) -> PoolView:
        """
        查询本次北京自然日，不回退到最近成功日期。
        """
        with self._storage.transaction() as transaction:
            snapshot = transaction.get_configuration(pool_id)
            return PoolView(
                snapshot,
                transaction.get_pool_day(pool_id, self._clock.now().astimezone(BEIJING).date(), snapshot.source_id),
            )

    def submit(self, request: OperationRequest) -> TaskProgress:
        """
        原子接收请求与快照；重复请求返回原进度，不加入发送队列。
        """
        deadline = Deadline(self._clock.monotonic() + self._timeout_seconds)
        self._check_accepting()
        if request.action == OperationAction.POOL_POLL:
            raise RequestConflict("股池轮询仅允许可信调度入口，人工不能伪造调度动作。")
        with self._lock, self._storage.transaction() as transaction:
            with self._admission:
                if self._stopped:
                    raise ContractViolation("核心已停止接收新请求。")
            if request.action not in (
                OperationAction.BUY,
                OperationAction.PULL_CANDIDATES,
                OperationAction.SCREEN_CANDIDATES,
                OperationAction.PULL_AND_SCREEN,
                OperationAction.SELL,
                OperationAction.SELL_RESUME,
                OperationAction.STATUS_CHECK,
                OperationAction.ORDER_QUERY,
                OperationAction.ORDER_CANCEL,
                OperationAction.ORDER_RETRY,
            ):
                raise ContractViolation("action：不支持的核心动作。")
            previous = transaction.get_task(request.request_id)
            if previous is not None:
                if (
                    previous.request.action,
                    previous.request.target_id or previous.request.resume_order_id or previous.request.pool_id,
                    previous.request.combination_id,
                ) != (
                    request.action,
                    request.target_id or request.resume_order_id or request.pool_id,
                    request.combination_id,
                ):
                    raise RequestConflict("请求标识已用于其他股池或动作，请使用新请求。")
                return replace(previous, running=previous.request.request_id in self._running)
            target = request.target_id or request.resume_order_id or request.pool_id
            original_task = next(
                (saved for saved in self._storage.tasks() if any(order.order_id == target for order in saved.orders)),
                None,
            )
            original = (
                next((order for order in original_task.orders if order.order_id == target), None)
                if original_task
                else None
            )
            if original is not None and request.action in (
                OperationAction.ORDER_CANCEL,
                OperationAction.ORDER_RETRY,
                OperationAction.SELL_RESUME,
                OperationAction.ORDER_QUERY,
            ):
                request = replace(
                    request,
                    pool_id=original.plan.context.pool_id,
                    security=original.plan.security,
                    resume_order_id=target
                    if request.action == OperationAction.SELL_RESUME
                    else request.resume_order_id,
                    target_id=target,
                )
            missing = False
            try:
                snapshot = transaction.get_configuration(request.pool_id)
            except KeyError:
                snapshot = ConfigurationSnapshot(
                    str(uuid4()),
                    max((item.version for item in transaction.configurations()), default=0),
                    request.pool_id,
                    "",
                    Decimal(0),
                    (),
                    0,
                    False,
                )
                missing = request.action != OperationAction.STATUS_CHECK and not (
                    request.action == OperationAction.ORDER_QUERY and not request.target_id
                )
            if request.combination_id is not None and request.action not in (
                OperationAction.PULL_AND_SCREEN,
                OperationAction.BUY,
            ):
                raise ContractViolation("仅拉取并筛选或买入检查可指定组合。", fields=("combination_id",))
            if (
                snapshot.configuration
                and snapshot.configuration.combinations is not None
                and request.action
                in (
                    OperationAction.BUY,
                    OperationAction.PULL_AND_SCREEN,
                    OperationAction.ORDER_RETRY,
                    OperationAction.PULL_CANDIDATES,
                    OperationAction.SCREEN_CANDIDATES,
                )
            ):
                combination_id = request.combination_id or (
                    original_task.snapshot.combination_id
                    if request.action == OperationAction.ORDER_RETRY and original_task
                    else None
                )
                combination = snapshot.for_combination(combination_id) if combination_id is not None else None
                if combination is None:
                    raise ContractViolation("请选择该股池下仍保留的组合。", fields=("combination_id",))
                snapshot = combination
            elif request.combination_id is not None:
                raise ContractViolation("该股池没有此组合。", fields=("combination_id",))
            if (
                request.action
                in (OperationAction.ORDER_CANCEL, OperationAction.ORDER_RETRY, OperationAction.SELL_RESUME)
                and original is None
            ):
                missing = True
            if request.action == OperationAction.ORDER_RETRY and original is not None:
                ledger = transaction.get_ledger()
                if (
                    request.trigger != OperationTrigger.MANUAL
                    or original.side != Side.BUY
                    or original.state not in (OrderState.REJECTED, OrderState.CANCELLED_REMAINING)
                    or any(
                        fill.reference
                        == (
                            original.reconciled_reference
                            or (original.send_evidence.reference if original.send_evidence else None)
                        )
                        for fill in ledger.fills
                    )
                    or original.order_evidence is not None
                    and original.order_evidence.filled_quantity != 0
                ):
                    missing = True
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
            if (
                request.action == OperationAction.PULL_AND_SCREEN
                and not missing
                and self._pools is not None
                and snapshot.selection is None
            ):
                snapshot = replace(snapshot, selection=self._pools.selection_identity(snapshot.configuration))
            context = RunContext(
                request.request_id,
                str(uuid4()),
                request.pool_id,
                self._clock.now().astimezone(BEIJING).date(),
                snapshot.version,
                snapshot.snapshot_id,
            )
            task = TaskProgress(
                request,
                context,
                snapshot,
                TaskStatus.BLOCKED if missing else TaskStatus.QUEUED,
                message="目标不存在或原单不满足安全人工重试条件。" if missing else "",
                created_at=self._clock.now(),
                updated_at=self._clock.now(),
                error_code="invalid_target" if missing else None,
            )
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
            if not missing:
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

                def priority(request_id: str) -> tuple[int, str]:
                    pending = self._storage.get_task(request_id)
                    assert pending is not None
                    configuration = pending.snapshot.configuration
                    return (configuration.processing_order if configuration else 0, pending.context.pool_id)

                request_id = min(self._pending, key=priority)
                self._pending.remove(request_id)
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
                self._running.add(request_id)
                try:
                    result = self._run(task)
                except StorageUnavailable:
                    raise
                except Exception:
                    saved = self._storage.get_task(request_id) or task
                    self._workflow.save_progress(
                        replace(
                            saved,
                            running=False,
                            status=TaskStatus.REVIEW_REQUIRED
                            if any(order.possibly_sent_at for order in saved.orders)
                            else TaskStatus.BLOCKED,
                            error_code="execution_failure",
                            message="本次执行未完成，请查询原记录并核对；不会自动重发。",
                        )
                    )
                    raise
                finally:
                    self._running.discard(request_id)
                if task.request.action in (
                    OperationAction.STATUS_CHECK,
                    OperationAction.ORDER_QUERY,
                    OperationAction.ORDER_CANCEL,
                ):
                    return self._workflow.save_progress(result)
                return result

    def _run(self, task: TaskProgress) -> TaskProgress:
        if task.request.action == OperationAction.POOL_POLL:
            if not self._workflow.poll_current(task):
                return self._workflow.save_progress(
                    replace(task, status=TaskStatus.BLOCKED, message="轮询窗口、日期或计划已失效，不补跑。")
                )
            if self._pools is not None:
                task = self._workflow.pull_candidates(task, self._pools)
                if task.status != TaskStatus.COMPLETED:
                    return task
            return self._workflow.execute(
                task,
                published=self._pools is not None,
                screening_only=not self._workflow.automatic_current(task, Side.BUY),
                pools=self._pools,
            )
        if task.request.action in (OperationAction.STATUS_CHECK, OperationAction.ORDER_QUERY):
            originals = tuple(
                saved
                for saved in self._storage.tasks()
                if saved.request != task.request
                and saved.orders
                and any(order.status not in (TaskStatus.COMPLETED, TaskStatus.BLOCKED) for order in saved.orders)
            )
            queries = []
            for saved in originals:
                result = self._workflow.reconcile(saved)
                queries.extend(result.queries[len(saved.queries) :])
            if queries:
                return replace(
                    task,
                    queries=tuple(queries),
                    status=TaskStatus.BLOCKED if any(item.error for item in queries) else TaskStatus.COMPLETED,
                    message="当前账户和全部未决原单证据已查询，原单终态以可靠核对记录为准。"
                    if not any(item.error for item in queries)
                    else "账户查询未完整完成，请查看原单记录和暂停原因。",
                )
            state = self._storage.get_recovery()
            if not state.query_scopes:
                return replace(
                    task, status=TaskStatus.WAITING, message="缺少已确认的账户查询市场范围，尚未查询账户；管理仍可用。"
                )
            observed_count = len(state.observations)
            for scope in state.query_scopes:
                state = self._workflow.recovery().query_account(scope)
            failed = any(item.error for item in state.observations[observed_count:])
            return replace(
                task,
                status=TaskStatus.BLOCKED if failed else TaskStatus.COMPLETED,
                message="当前账户查询已完成。" if not failed else "当前账户查询证据不足，请查看暂停原因。",
            )
        if task.request.action == OperationAction.ORDER_CANCEL:
            originals = tuple(
                saved
                for saved in self._storage.tasks()
                if saved.request != task.request
                and saved.orders
                and (any(order.order_id == task.request.target_id for order in saved.orders))
            )
            queries = []
            for saved in originals:
                result = self._workflow.cancel(saved, task.request.target_id or "", task.request.request_id)
                queries.extend(result.queries)
            return replace(
                task,
                status=TaskStatus.COMPLETED,
                queries=tuple(queries),
                message="原单撤单请求已处理，撤单回显不表示余量最终取消。",
            )
        if task.request.action in (OperationAction.SELL, OperationAction.SELL_RESUME):
            return self._workflow.sell(task)
        if task.request.action in (OperationAction.PULL_CANDIDATES, OperationAction.PULL_AND_SCREEN):
            if self._pools is None:
                raise ContractViolation("股池能力未配置。")
            pulled = self._workflow.pull_candidates(task, self._pools)
            if task.request.action == OperationAction.PULL_CANDIDATES or pulled.status != TaskStatus.COMPLETED:
                return pulled
            return self._workflow.execute(pulled, screening_only=True)
        return self._workflow.execute(
            task,
            published=self._pools is not None or task.request.action == OperationAction.SCREEN_CANDIDATES,
            screening_only=task.request.action == OperationAction.SCREEN_CANDIDATES,
            pools=self._pools,
        )

    def get_progress(self, request_id: str) -> TaskProgress | None:
        """
        仅返回可靠存储中已有的任务事实。
        """
        found = self._storage.get_task(request_id)
        return replace(found, running=request_id in self._running) if found else None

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
