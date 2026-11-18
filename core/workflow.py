"""
候选、筛选、计划、发送与核算的事务编排；具体算法由注入合同实现。
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from contracts.acceptance import (
    AcceptanceAction,
    AcceptanceCapability,
    AcceptanceRequest,
    AcceptanceRequirement,
    AcceptanceScope,
    ImplementationIdentity,
    IndependentAcceptance,
)
from contracts.common import Clock, Exchange, Security, Side, current_deadline, operation_budget
from contracts.configuration import ConfigurationSnapshot
from contracts.core import (
    CancelAction,
    CancelState,
    OperationAction,
    OperationTrigger,
    OrderProgress,
    OrderState,
    QueryObservation,
    TaskProgress,
    TaskStatus,
    account_query_ids,
)
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.execution_rules import BuyingInput, BuyingRules, BuyPlan, SellingRules
from contracts.factors import CandidateScreening, FactorVerdict, Screening, ScreeningResult
from contracts.lifecycle import ExecutionMode, SendGate
from contracts.management import BudgetView, PositionView, TimeRecoveryRequest
from contracts.market import (
    CalendarDayStatus,
    CalendarRecovery,
    CalendarRequest,
    CalendarResult,
    MarketCacheReader,
    OpeningRequest,
    QuoteField,
    QuoteRequest,
    QuoteResult,
    ResultStatus,
    UnifiedMarket,
)
from contracts.market_rules import MarketDecision, RuleInputProvider, RuleRequest, TradeRules, TradingAction
from contracts.pools import BatchStatus, CandidateBatch, CandidateSource, PoolDay, Pools
from contracts.portfolio import Ledger, Portfolio, TradingPause
from contracts.recovery import AccountQueryScope
from contracts.storage import CommitOutcome, Storage, Transaction
from contracts.terminal import (
    AccountSnapshot,
    CancelRequest,
    EvidenceKind,
    LateEvidence,
    QueryRequest,
    QueryResult,
    SendEvidence,
    SendStatus,
    SubmitRequest,
    Terminal,
    TerminalCall,
    TerminalCapabilities,
    TerminalFeature,
)
from core.input_market import InputMarket
from core.reconciliation import (
    account_prepared_orders,
    observe_account,
    prepare_order,
    validate_fill_set,
    validate_query,
)
from core.recovery import RecoveryService
from core.selection_review import same_selection_basis
from core.time_safety import TimeSafety

BEIJING = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class _SendReview:
    still_current: Callable[[], bool]

    def is_set(self) -> bool:
        """
        终端排队结束时再检查，读取失败按禁止发送处理。
        """
        try:
            return not self.still_current()
        except Exception:  # noqa: BLE001
            return True


def commit(transaction: Transaction) -> None:
    """
    只有可靠成功才放行后续阶段，提交不确定性不能解释为已安全保存。
    """
    if transaction.commit() != CommitOutcome.COMMITTED:
        raise StorageUnavailable("交易记录提交失败或无法确认，请核对记录；不会自动发送。")


class Workflow:
    """
    显式注入闭环能力，构造不启动工作且不识别具体实现类型。
    """

    def __init__(
        self,
        storage: Storage,
        clock: Clock,
        candidates: CandidateSource,
        screening: Screening,
        market: UnifiedMarket,
        market_rules: TradeRules,
        buying: BuyingRules,
        portfolio: Portfolio,
        terminal: Terminal,
        acceptance: IndependentAcceptance,
        *,
        rule_inputs: RuleInputProvider,
        mode: ExecutionMode,
        send_gate: SendGate,
        selling: SellingRules | None = None,
        calendar_recovery: CalendarRecovery | None = None,
    ) -> None:
        self._storage = storage
        self._clock = clock
        self._candidates = candidates
        self._screening = screening
        self._market = market
        self._market_rules = market_rules
        self._buying = buying
        self._portfolio = portfolio
        self._terminal = terminal
        self._acceptance = acceptance
        self._rule_inputs = rule_inputs
        self._mode = mode
        self._send_gate = send_gate
        self._selling = selling
        self._calendar_recovery = calendar_recovery
        self._time_safety: TimeSafety | None = None
        self._calendar_cache: MarketCacheReader | None = None

    def bind_calendar_cache(self, cache: MarketCacheReader | None) -> None:
        """
        注入全部日历实际覆盖供明确时间恢复重验，不读取实现数据库。
        """
        self._calendar_cache = cache

    def observe_calendar_conflicts(self) -> None:
        """
        已知日历冲突提升为运行级持久暂停，不因来源回原值自动解除。
        """
        if self._calendar_cache is not None and self._time_safety is not None:
            cache = self._calendar_cache.read_market_cache()
            if any(day.status == CalendarDayStatus.CONFLICT for day in cache.calendar_days) or any(
                day.status == CalendarDayStatus.CONFLICT for result in cache.calendars for day in result.days
            ):
                self._time_safety.pause_calendar("已知日历冲突，请完整核对全部缓存覆盖后明确恢复。")

    def bind_time_safety(self, safety: TimeSafety) -> None:
        """
        唯一核心构造时绑定运行级门禁，不创建另一个发送器。
        """
        self._time_safety = safety

    def verify_time_recovery(self, request: TimeRecoveryRequest) -> None:
        """
        重新核验当前北京日期、实际阶段及全部已缓存日历覆盖，失败保持暂停。
        """
        probe = Security(Exchange.SH, "600000", True)
        rules = self._market_rules.evaluate_trade(
            RuleRequest(
                probe,
                request.confirmed_date,
                TradingAction.CANCEL,
                self._clock.now(),
                self._clock.monotonic(),
                None,
                self._rule_inputs.get(probe, request.confirmed_date),
            )
        )
        if rules.phase is None or rules.phase.name != request.confirmed_phase:
            raise ContractViolation("核对阶段与当前市场实际阶段不一致。")
        requests = (CalendarRequest(Exchange.SH, request.confirmed_date, request.confirmed_date),)
        if self._calendar_cache is not None:
            requests = tuple(
                dict.fromkeys(
                    (*requests, *(item.request for item in self._calendar_cache.read_market_cache().calendars))
                )
            )
        if request.scope == "calendar" and self._calendar_recovery is None:
            raise ContractViolation("完整日历恢复能力未装配。")
        results = (
            self._calendar_recovery.reconcile_calendars(requests, current_deadline(self._clock))
            if request.scope == "calendar" and self._calendar_recovery is not None
            else tuple(self._market.calendar(item, current_deadline(self._clock), refresh=True) for item in requests)
        )
        for calendar_request, result in zip(requests, results, strict=True):
            expected = tuple(
                calendar_request.start + timedelta(days=i)
                for i in range((calendar_request.end - calendar_request.start).days + 1)
            )
            if (
                result.request != calendar_request
                or result.status != ResultStatus.AVAILABLE
                or result.coverage != expected
            ):
                raise ContractViolation("日历全部实际覆盖未确认。")
            if any(
                not day.evidence
                or any(not 0 <= (self._clock.now() - item.fetched_at).total_seconds() <= 86400 for item in day.evidence)
                for day in result.days
            ):
                raise ContractViolation("日历原始证据缺失或年龄超出 [0,24h]。")
            if (
                calendar_request.start <= request.confirmed_date <= calendar_request.end
                and not next(day for day in result.days if day.trading_date == request.confirmed_date).is_trading_day
            ):
                raise ContractViolation("当前北京自然日尚未确认交易日。")
        at = self._clock.now()
        phase = self._market_rules.evaluate_trade(
            RuleRequest(
                probe,
                at.astimezone(BEIJING).date(),
                TradingAction.CANCEL,
                at,
                self._clock.monotonic(),
                None,
                self._rule_inputs.get(probe, at.astimezone(BEIJING).date()),
            )
        )
        if (
            at.astimezone(BEIJING).date() != request.confirmed_date
            or phase.phase is None
            or phase.phase.name != request.confirmed_phase
        ):
            raise ContractViolation("日历核验返回后当前北京日期或阶段已变化，请重新核对。")

    def automatic_current(self, task: TaskProgress, side: Side) -> bool:
        """
        读取该侧当前授权及任务接收时的可信轮次，关闭再开启不能复活旧任务。
        """
        with self._storage.transaction() as transaction:
            return self._automatic_current(transaction, task, side)

    def _automatic_current(self, transaction: Transaction, task: TaskProgress, side: Side) -> bool:
        state = transaction.get_scheduler()
        trigger = next((item for item in state.admissions if item.request.request_id == task.request.request_id), None)
        authorization = getattr(transaction.get_recovery().authorization, side.value)
        return bool(
            trigger
            and trigger.epoch == state.epoch
            and task.snapshot.trading_enabled
            and task.snapshot.authorization_generation
            == authorization.generation_for(task.context.pool_id, task.snapshot.combination_id)
        )

    def poll_current(self, task: TaskProgress) -> bool:
        """
        执行时复核当前配置及 [start,end) 北京窗口，轮询仍可独立筛选。
        """
        if self._time_safety is not None and not self._time_safety.check():
            return False
        with self._storage.transaction() as transaction:
            current = transaction.get_configuration(task.context.pool_id)
            if task.snapshot.combination_id is not None:
                current = current.for_combination(task.snapshot.combination_id)
                if current is None or current.polling_generation != task.snapshot.polling_generation:
                    return False
            elif current.configuration is None or current.configuration.combinations is not None:
                return False
            config = current.configuration
            state = transaction.get_scheduler()
            trigger = next(
                (item for item in state.admissions if item.request.request_id == task.request.request_id), None
            )
            now = self._clock.now().astimezone(BEIJING)
            return bool(
                trigger
                and trigger.epoch == state.epoch
                and config
                and config.polling_enabled
                and now.date() == task.context.trading_date
                and config.polling_start <= now.strftime("%H:%M") < config.polling_end
            )

    def stop(self) -> None:
        """
        立即关闭共用发送放行点，不等待正在进行的外部调用。
        """
        self._send_gate.stop()

    def automation_ready(self) -> bool:
        """
        模拟仅支持隔离能力；生产需当前账户与真实终端独立证据，发送仍逐项复核。
        """
        capabilities = self._terminal.capabilities()
        return self._mode == ExecutionMode.SIMULATION and any(
            item.feature == TerminalFeature.BUY and item.supported and item.available for item in capabilities.features
        )

    def terminal_ready(self) -> bool:
        """
        当前账户买卖、资金与查询能力独立于现场验收，不能自证生产放行。
        """
        features = self._terminal.capabilities().features
        return all(
            any(item.feature == feature and item.supported and item.available for item in features)
            for feature in (
                TerminalFeature.BUY,
                TerminalFeature.SELL,
                TerminalFeature.FUNDS,
                TerminalFeature.POSITIONS,
                TerminalFeature.ORDERS,
                TerminalFeature.FILLS,
            )
        )

    def save_progress(self, task: TaskProgress) -> TaskProgress:
        """
        供统一队列可靠保存执行生命周期，不建立另一发送路径。
        """
        return self._save(task)

    def terminal_capabilities(self) -> TerminalCapabilities:
        """
        读取声明及当前可用能力，返回合同而非终端实现状态。
        """
        return self._terminal.capabilities()

    def public_finances(
        self,
        ledger: Ledger,
        snapshots: tuple[ConfigurationSnapshot, ...],
        account: AccountSnapshot | None,
        calendars: tuple[CalendarResult, ...],
        today: date,
    ) -> tuple[tuple[BudgetView, ...], tuple[PositionView, ...]]:
        """
        管理查询只消费领域只读合同，不重新筛选、预占或发送。
        """
        return self._portfolio.public_budgets(ledger, snapshots, account), self._portfolio.public_positions(
            ledger, account, calendars, today
        )

    def sell(self, task: TaskProgress) -> TaskProgress:
        """
        持仓卖出检查独立于候选轮询，复用同一账户终端与发送约束。
        """
        from core.selling import execute_sell

        self.observe_calendar_conflicts()
        if self._time_safety is not None and not self._time_safety.check():
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="时间或日历暂停，不能卖出。"))
        if self._selling is None:
            raise ContractViolation("卖出规则能力未配置。")
        return execute_sell(self, task, self._selling)

    @property
    def account_id(self) -> str:
        """
        返回恢复及查询绑定的同一终端账户。
        """
        return self._terminal.account_id

    def recovery(self) -> RecoveryService:
        """
        使用同一存储、核算与终端查询构建无状态恢复编排。
        """
        return RecoveryService(self._storage, self._clock, self._portfolio, self.account_id, self.query_evidence)

    def query_evidence(self, scope: AccountQueryScope, history_start: date) -> QueryObservation:
        """
        事务外只读查询同一终端确认当前能力，独立验收通过后才消费；不发送委托。
        """
        today = self._clock.now().astimezone(BEIJING).date()
        request = QueryRequest(today, history_start, today, str(uuid4()))
        result: QueryResult | None = None
        try:
            result = self._terminal.query(request, call=TerminalCall(current_deadline(self._clock).expires_at))
            capabilities = self._terminal.capabilities()
            acceptance_scope = AcceptanceScope(
                scope.security.exchange, scope.board, today, today, "原生日期", "", self.account_id
            )
            requirements = tuple(
                AcceptanceRequirement(
                    ImplementationIdentity(
                        capabilities.adapter_id, capabilities.adapter_version, self._mode == ExecutionMode.SIMULATION
                    ),
                    AcceptanceCapability.QUERY,
                    acceptance_scope,
                    any(item.feature == feature and item.supported for item in capabilities.features),
                    any(item.feature == feature and item.available for item in capabilities.features),
                )
                for feature in (
                    TerminalFeature.FUNDS,
                    TerminalFeature.POSITIONS,
                    TerminalFeature.ORDERS,
                    TerminalFeature.FILLS,
                )
                + ((TerminalFeature.HISTORY,) if history_start < today else ())
            )
            expected = AcceptanceRequest(
                self.account_id, scope.security, today, AcceptanceAction.QUERY, self._clock.now(), requirements
            )
            decision = self._acceptance.evaluate(expected)
            if (
                capabilities.account_id != self.account_id
                or decision.account_id != expected.account_id
                or decision.security != expected.security
                or decision.trading_date != today
                or decision.action != expected.action
                or not decision.allowed
                or tuple(item.requirement for item in decision.checks) != requirements
                or not all(item.accepted and item.supported and item.current_available for item in decision.checks)
                or self._mode == ExecutionMode.PRODUCTION
                and not decision.production_allowed
            ):
                raise ContractViolation("本次账户查询独立验收不足。")
            error = (
                ""
                if validate_query(result, request, self.account_id, self._clock.now())
                else "当前账户证据不完整或不新鲜。"
            )
        except Exception:  # noqa: BLE001
            error = "独立账户查询失败或验收不足。"
        return QueryObservation(request, self._clock.now(), result, error)

    def pull_candidates(self, task: TaskProgress, pools: Pools) -> TaskProgress:
        """
        拉取与交易共用任务身份；请求前及返回后核验日期，批次与任务共同提交。
        """
        context = task.context
        day = context.trading_date
        source_id = task.snapshot.source_id if task.snapshot.combination_id is not None else None
        audit_batch = task.request.action == OperationAction.PULL_AND_SCREEN or source_id is not None
        if not self._market.is_trading_date(day) or self._clock.now().astimezone(BEIJING).date() != day:
            blocked = replace(task, status=TaskStatus.BLOCKED, message="本次日期不是已确认交易日或请求已跨日。")
            return self._save(self._blocked_batch_audit(blocked) if audit_batch else blocked)
        with self._storage.transaction() as transaction:
            previous = transaction.get_pool_day(context.pool_id, day, source_id)
        if previous is not None and previous.batch is not None and previous.batch.source_id != task.snapshot.source_id:
            received = CandidateBatch(
                str(uuid4()),
                context.pool_id,
                task.snapshot.source_id,
                day,
                self._clock.now(),
                (),
                BatchStatus.CONFLICT,
                "当天完整批次来自其他来源，保留原批次。",
            )
        else:
            received = pools.acquire(task.snapshot, day)
        if (
            not self._market.is_trading_date(day)
            or self._clock.now().astimezone(BEIJING).date() != day
            or received.pool_id != context.pool_id
            or received.source_id != task.snapshot.source_id
            or received.trading_date != day
        ):
            blocked = replace(task, status=TaskStatus.BLOCKED, message="来源返回后日期或批次身份不符，未发布结果。")
            if audit_batch:
                blocked = self._blocked_batch_audit(
                    blocked
                    if source_id is not None
                    else replace(blocked, batch=received, context=replace(context, batch_id=received.batch_id))
                )
            return self._save(blocked)
        with self._storage.transaction() as transaction:
            record = replace(
                pools.resolve(transaction.get_pool_day(context.pool_id, day, source_id), received), source_id=source_id
            )
            latest = record.latest
            task = replace(
                task,
                batch=latest,
                context=replace(context, batch_id=latest.batch_id),
                status=TaskStatus.COMPLETED
                if latest.status == BatchStatus.VALID
                else TaskStatus.WAITING
                if latest.status == BatchStatus.PENDING
                else TaskStatus.BLOCKED,
                message=latest.reason,
            )
            transaction.put_pool_day(record)
            if audit_batch:
                if latest.status == BatchStatus.VALID:
                    transaction.put_task(replace(task, status=TaskStatus.QUEUED))
                else:
                    task = self._blocked_batch_audit(task)
                    transaction.put_task(task)
            else:
                transaction.put_task(task)
            commit(transaction)
        return task

    @staticmethod
    def _blocked_batch_audit(task: TaskProgress) -> TaskProgress:
        reason = task.message or "候选批次未确认，方案未执行。"
        rows = (
            tuple(
                CandidateScreening(stock.security, FactorVerdict.NOT_RUN, (), reason) for stock in task.batch.candidates
            )
            if task.batch
            else ()
        )
        return replace(task, screening=ScreeningResult(task.context, rows, (), reason))

    def execute(
        self, task: TaskProgress, *, published: bool = False, screening_only: bool = False, pools: Pools | None = None
    ) -> TaskProgress:
        """
        分阶段可靠保存，外部行情和终端调用期间不持有写事务。
        """
        self.observe_calendar_conflicts()
        if self._time_safety is not None and not self._time_safety.check():
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="时间或日历持续暂停，请明确核对恢复。"))
        if screening_only and (
            not self._market.is_trading_date(task.context.trading_date)
            or self._clock.now().astimezone(BEIJING).date() != task.context.trading_date
        ):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="筛选日期不是本次已确认交易日。"))
        if task.batch is not None and (
            task.request.action == OperationAction.PULL_AND_SCREEN or task.snapshot.combination_id is not None
        ):
            batch = task.batch
        elif published:
            with self._storage.transaction() as transaction:
                day = transaction.get_pool_day(
                    task.context.pool_id,
                    task.context.trading_date,
                    task.snapshot.source_id if task.snapshot.combination_id is not None else None,
                )
            if day is None or day.batch is None or day.latest.status != BatchStatus.VALID:
                return self._save(
                    replace(task, status=TaskStatus.BLOCKED, message="当天有效完整批次不可用，请先拉取候选。")
                )
            batch = day.batch
        else:
            batch = self._candidates.acquire(task.snapshot, task.context.trading_date)
        if (
            batch.trading_date != task.context.trading_date
            or batch.pool_id != task.context.pool_id
            or batch.source_id != task.snapshot.source_id
            or batch.status != BatchStatus.VALID
        ):
            return self._save(
                replace(task, batch=batch, status=TaskStatus.BLOCKED, message="候选批次身份或有效性不足，不能交易。")
            )
        context = replace(task.context, batch_id=batch.batch_id)
        try:
            inputs_market = InputMarket(self._market)
            screening_snapshot = (
                replace(task.snapshot, selection=None)
                if task.request.action == OperationAction.SCREEN_CANDIDATES
                else task.snapshot
            )
            screened = self._screening.screen(context, batch, screening_snapshot, inputs_market)
        except ContractViolation:
            return self._save(
                replace(
                    task,
                    context=context,
                    batch=batch,
                    status=TaskStatus.BLOCKED,
                    message="因子配置不可用，请检查定义及显式参数。",
                )
            )
        task = replace(task, context=context, batch=batch, screening=screened)
        enabled = tuple(item for item in task.snapshot.factors if item.enabled)
        ordered = screened.ordered
        if (
            screened.context != context
            or tuple(item.security for item in screened.candidates) != tuple(item.security for item in batch.candidates)
            or (
                ordered is not None
                and (
                    len(set(ordered)) != len(ordered)
                    or bool(screened.blocked_reason and ordered)
                    or (
                        not screened.blocked_reason
                        and set(ordered)
                        != {item.security for item in screened.candidates if item.verdict == FactorVerdict.PASS}
                    )
                    or any(
                        not item.reason
                        or not isinstance(item.verdict, FactorVerdict)
                        or (
                            item.score is not None
                            and (not isinstance(item.score, Decimal) or not item.score.is_finite())
                        )
                        or (item.rank is not None and (type(item.rank) is not int or item.rank <= 0))
                        for item in screened.candidates
                    )
                )
            )
            or ordered is None
            and any(
                tuple((factor.factor_id, factor.parameters) for factor in item.factors)
                != tuple((factor.factor_id, factor.parameters) for factor in enabled)
                or any(
                    not isinstance(factor.verdict, FactorVerdict)
                    or not factor.comparison
                    or not factor.reason
                    or (
                        factor.value is not None
                        and (not isinstance(factor.value, Decimal) or not factor.value.is_finite())
                    )
                    or (factor.verdict != FactorVerdict.UNCOMPUTABLE and factor.value is None)
                    for factor in item.factors
                )
                or item.verdict
                != (
                    FactorVerdict.REJECT
                    if any(factor.verdict == FactorVerdict.REJECT for factor in item.factors)
                    else FactorVerdict.UNCOMPUTABLE
                    if any(factor.verdict == FactorVerdict.UNCOMPUTABLE for factor in item.factors)
                    else FactorVerdict.PASS
                )
                for item in screened.candidates
            )
        ):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="筛选轮身份、完整性或三态解释不一致。"))
        if screened.blocked_reason:
            return self._save(replace(task, status=TaskStatus.BLOCKED, message=screened.blocked_reason))
        if screening_only:
            if self._clock.now().astimezone(BEIJING).date() != context.trading_date or not self._market.is_trading_date(
                context.trading_date
            ):
                return self._save(replace(task, status=TaskStatus.BLOCKED, message="筛选返回后日期已失效。"))
            return self._save(
                replace(
                    task,
                    status=TaskStatus.COMPLETED,
                    message="完整批次筛选完成。" if ordered or ordered is None else "筛选完成，本轮无入选候选。",
                )
            )
        if not batch.candidates:
            return self._save(replace(task, status=TaskStatus.COMPLETED, message="有效空批次，无候选。"))
        eligible = (
            ordered
            if ordered is not None
            else tuple(item.security for item in screened.candidates if item.verdict == FactorVerdict.PASS)
        )
        if not eligible:
            return self._save(replace(task, status=TaskStatus.COMPLETED, message="没有通过筛选的候选。"))
        try:
            account = self._account(context.trading_date, f"{context.operation_id}:prepare")
            task = replace(task, account_snapshot=account)
            ledger = self._storage.get_ledger()
            capacity = self._portfolio.buying_capacity(ledger, task.snapshot, account)
            inputs = self._inputs(task, inputs_market, ledger)
            items = self._buying.plan_batch(context, task.snapshot, screened, inputs, capacity, account)
        except StorageUnavailable:
            raise
        # 注入能力失败时保持阻断，不用旧账户或隐式规则默认值继续计划。
        except Exception:  # noqa: BLE001
            self._pause_account("账户或买入计划证据取得失败。")
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="账户或买入计划依据不足。"))
        if tuple(item.security for item in items) != tuple(item.security for item in screened.candidates):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="计划解释未覆盖完整批次。"))
        planned = {item.security: item.plan for item in items if item.plan is not None}
        plans = (
            tuple(planned[security] for security in ordered if security in planned)
            if ordered is not None
            else tuple(sorted(planned.values(), key=lambda plan: plan.plan_id))
        )
        if (
            len(plans) != len(planned)
            or any(security != plan.security for security, plan in planned.items())
            or any(plan.context != context or plan.quantity <= 0 or not plan.limit_price.is_finite() for plan in plans)
        ):
            return self._save(replace(task, status=TaskStatus.BLOCKED, message="计划身份、数量或价格不满足同轮合同。"))
        if not plans:
            return self._save(replace(task, buy_items=items, status=TaskStatus.BLOCKED, message="完整批次无可买计划。"))
        orders = tuple(
            OrderProgress(
                f"{context.operation_id}:buy:{index}",
                plan,
                TaskStatus.PREPARED,
                board=next(
                    (
                        value.rules.board
                        for value in inputs
                        if value.security == plan.security and value.rules is not None
                    ),
                    None,
                ),
            )
            for index, plan in enumerate(plans, 1)
        )
        task = replace(
            task, buy_items=items, orders=orders, plan=plans[0], order_id=orders[0].order_id, status=TaskStatus.PREPARED
        )
        with self._storage.transaction() as transaction:
            if not self._current(transaction, task, published):
                transaction.rollback()
                return self._save(
                    replace(
                        task,
                        orders=(),
                        plan=None,
                        order_id=None,
                        status=TaskStatus.BLOCKED,
                        message="当前批次、日期或配置已失效。",
                    )
                )
            ledger = replace(transaction.get_ledger(), cash=account.available_cash)
            try:
                for order in orders:
                    assert isinstance(order.plan, BuyPlan)
                    ledger = self._portfolio.reserve(ledger, task.snapshot, order.plan, order.order_id)
            except ContractViolation:
                transaction.rollback()
                return self._save(
                    replace(
                        task,
                        orders=tuple(replace(order, status=TaskStatus.BLOCKED) for order in orders),
                        status=TaskStatus.BLOCKED,
                        message="整批预占复核失败，未发布任何预占。",
                    )
                )
            transaction.put_ledger(ledger)
            transaction.put_task(task)
            if not published:
                transaction.put_pool_day(PoolDay(context.pool_id, context.trading_date, batch, batch))
            commit(transaction)
        for index, order in enumerate(orders):
            assert isinstance(order.plan, BuyPlan)
            fresh_market = InputMarket(self._market, refresh=True)
            try:
                if ordered is not None and pools is not None:
                    reviewed = pools.acquire(task.snapshot, context.trading_date)
                    if (
                        reviewed.status != BatchStatus.VALID
                        or reviewed.pool_id != batch.pool_id
                        or reviewed.source_id != batch.source_id
                        or reviewed.trading_date != batch.trading_date
                        or reviewed.candidates != batch.candidates
                    ):
                        return self._block_prepared(task, index, "同源整批候选无法确认，停止剩余计划。")
                fresh_screened = self._screening.screen(context, batch, task.snapshot, fresh_market)
            except Exception:  # noqa: BLE001
                return self._block_prepared(task, index, "发送前无法重新确认整批选股依据，停止剩余计划。")
            if ordered is not None and not same_selection_basis(screened, fresh_screened):
                return self._block_prepared(task, index, "整批选股依据已变化，停止剩余计划。")
            try:
                fresh_account = self._account(context.trading_date, f"{order.order_id}:recheck")
                fresh_inputs = self._inputs(task, fresh_market, self._storage.get_ledger(), planned=order.plan)
                value = next(value for value in fresh_inputs if value.security == order.plan.security)
                original = next(item for item in items if item.security == order.plan.security)
                if (
                    fresh_screened.context != context
                    or tuple(item.security for item in fresh_screened.candidates)
                    != tuple(item.security for item in screened.candidates)
                    or ordered is None
                    and any(
                        item.verdict != FactorVerdict.PASS
                        for item in fresh_screened.candidates
                        if item.security == order.plan.security
                    )
                    or value.reason
                    or any(
                        item.opening != new.opening
                        for item, new in zip(items, fresh_inputs, strict=True)
                        if item.opening is not None
                    )
                    or ordered is None
                    and original.opening != value.opening
                ):
                    raise ContractViolation("发送前因子、开盘版本或规则已失效。")
                plan = order.plan
                assert value.quote is not None
                if value.quote.book is None:
                    raise ContractViolation("发送前卖一缺失。")
                ask = next((level.price for level in value.quote.book.asks if level.rank == 1), None)
                if ask is None or ask > plan.limit_price:
                    raise ContractViolation("最新卖一超过固定限价，不重做计划。")
            # 单项外部能力异常不能被解释成安全的交易输入。
            except Exception:  # noqa: BLE001
                task = self._block_prepared(
                    task, index, "发送前日期、账户、因子、报价或独立验收复核失败。", remaining=False
                )
                continue
            self.observe_calendar_conflicts()
            if self._time_safety is not None and not self._time_safety.check():
                return self._block_prepared(task, index, "运行时钟或日历已暂停，未调用终端。")
            with self._storage.transaction() as transaction:
                ledger = transaction.get_ledger()
                reservation = next((item for item in ledger.reservations if item.order_id == order.order_id), None)
                if (
                    not self._current(transaction, task, True)
                    or not self._fresh(fresh_account, value.quote)
                    or self._paused(ledger, order.plan.security, context.pool_id)
                    or reservation is None
                    or reservation.plan_id != order.plan.plan_id
                    or reservation.security != order.plan.security
                    or reservation.pool_id != context.pool_id
                    or reservation.remaining_quantity != order.plan.quantity
                    or reservation.amount != order.plan.principal + order.plan.fee
                    or next(
                        (
                            position.quantity
                            for position in fresh_account.positions
                            if position.security == order.plan.security
                        ),
                        0,
                    )
                    != sum(holding.quantity for holding in ledger.holdings if holding.security == order.plan.security)
                    or any(
                        holding.security == order.plan.security
                        and holding.quantity > 0
                        and holding.pool_id == context.pool_id
                        for holding in ledger.holdings
                    )
                    or fresh_account.available_cash is None
                    or fresh_account.available_cash < sum((item.amount for item in ledger.reservations), Decimal(0))
                ):
                    transaction.rollback()
                    return self._block_prepared(task, index, "短事务复核配置、授权、暂停、现金或预占失败。")
                possible = replace(
                    order,
                    status=TaskStatus.POSSIBLY_SENT,
                    state=OrderState.SUBMITTING,
                    possibly_sent_at=self._clock.now(),
                )
                task = self._order_task(task, index, possible, TaskStatus.POSSIBLY_SENT)
                pause = TradingPause(
                    order.plan.security,
                    None,
                    "委托可能发送，保留预占等待可靠核对。",
                    self._clock.now(),
                    order_id=order.order_id,
                )
                transaction.put_ledger(replace(ledger, pauses=(*ledger.pauses, pause)))
                transaction.put_task(task)
                commit(transaction)
            if not self._send_gate.release():
                return self._save(
                    self._order_task(
                        task,
                        index,
                        replace(
                            possible,
                            status=TaskStatus.REVIEW_REQUIRED,
                            message="停止先于发送放行，保留已提交事实及预占。",
                        ),
                        TaskStatus.REVIEW_REQUIRED,
                    )
                )
            time_valid = self._time_safety is None or self._time_safety.check()
            with self._storage.transaction() as transaction:
                current = self._current(transaction, task, True)
            if not current or not time_valid:
                return self._save(
                    replace(
                        task, status=TaskStatus.REVIEW_REQUIRED, message="放行后配置、授权或日期已失效，未调用终端。"
                    )
                )
            try:
                evidence = self._terminal.submit(
                    SubmitRequest(
                        order.order_id,
                        self._terminal.account_id,
                        order.plan.security,
                        Side.BUY,
                        context.trading_date,
                        order.plan.quantity,
                        order.plan.limit_price,
                    ),
                    call=TerminalCall(current_deadline(self._clock).expires_at, self._send_review(task, True)),
                )
            # 已跨过可能发送事实提交点，异常不能证明安全未发送。
            except Exception:  # noqa: BLE001
                evidence = SendEvidence(SendStatus.UNKNOWN, None, "终端结果未知，保留预占待核对。")
            status = (
                TaskStatus.AWAITING_FILLS
                if evidence.status in (SendStatus.ACCEPTED, SendStatus.ECHO)
                and evidence.reference is not None
                and evidence.reference.account_id == self._terminal.account_id
                and evidence.reference.order_date == context.trading_date
                and evidence.reference.contract_number
                else TaskStatus.REVIEW_REQUIRED
            )
            state = (
                OrderState.ACCEPTED
                if evidence.status == SendStatus.ACCEPTED and (status == TaskStatus.AWAITING_FILLS)
                else OrderState.UNKNOWN
            )
            task = self._order_task(
                task, index, replace(possible, status=status, state=state, send_evidence=evidence), status
            )
            self._save(task)
            if status == TaskStatus.REVIEW_REQUIRED:
                return task
        return task

    def _send_review(self, task: TaskProgress, published: bool) -> _SendReview:
        deadline = current_deadline(self._clock)

        def current() -> bool:
            if self._send_gate.is_set() or deadline.remaining(self._clock) <= 0:
                return False
            with operation_budget(deadline), self._storage.transaction() as transaction:
                return self._current(transaction, task, published)

        return _SendReview(current)

    def _current(self, transaction: Transaction, task: TaskProgress, published: bool) -> bool:
        current = transaction.get_configuration(task.context.pool_id)
        day = transaction.get_pool_day(
            task.context.pool_id,
            task.context.trading_date,
            task.snapshot.source_id if task.snapshot.combination_id is not None else None,
        )
        if task.snapshot.combination_id is not None:
            current = current.for_combination(task.snapshot.combination_id)
        return (
            self._clock.now().astimezone(BEIJING).date() == task.context.trading_date
            and current_deadline(self._clock).remaining(self._clock) > 0
            and (
                current is not None if task.request.trigger == OperationTrigger.AUTOMATIC else current == task.snapshot
            )
            and not transaction.get_scheduler().pauses
            and (
                task.request.action != OperationAction.POOL_POLL
                or current is not None
                and current.configuration is not None
                and current.configuration.polling_enabled
                and current.configuration.polling_start
                <= self._clock.now().astimezone(BEIJING).strftime("%H:%M")
                < current.configuration.polling_end
            )
            and (
                task.request.trigger == OperationTrigger.MANUAL
                or self._automatic_current(
                    transaction,
                    task,
                    Side.SELL
                    if task.request.action in (OperationAction.SELL, OperationAction.SELL_RESUME)
                    else Side.BUY,
                )
            )
            and (
                task.request.action in (OperationAction.SELL, OperationAction.SELL_RESUME)
                or day is None
                and not published
                or day is not None
                and day.batch == task.batch
                and day.latest.status == BatchStatus.VALID
            )
        )

    def _paused(self, ledger: Ledger, security: Security, pool_id: str, side: Side = Side.BUY) -> bool:
        return any(
            (pause.security is None or pause.security == security)
            and (pause.pool_id is None or pause.pool_id == pool_id)
            and (not pause.sell_only or side == Side.SELL)
            for pause in ledger.pauses
        )

    def _fresh(self, account: AccountSnapshot, quote: QuoteResult | None, *, auction: bool = False) -> bool:
        now = self._clock.now()
        if quote is None or not auction and quote.book is None:
            return False
        evidence = quote.get(QuoteField.LAST).evidence + quote.get(QuoteField.TRADING).evidence
        if auction:
            evidence += quote.get(QuoteField.PRECLOSE).evidence
        elif quote.book is not None:
            evidence += quote.book.evidence
        return (
            bool(evidence)
            and 0 <= (now - account.started_at).total_seconds() <= 5
            and all(
                item.source_time is not None
                and item.source_time.utcoffset() is not None
                and item.fetched_at.utcoffset() is not None
                and 0 <= (now - item.source_time).total_seconds() <= 5
                and 0 <= (now - item.fetched_at).total_seconds() <= 5
                and 0 <= self._clock.monotonic() - item.fetched_monotonic <= 5
                for item in evidence
            )
        )

    def _pause_account(self, reason: str) -> None:
        with self._storage.transaction() as transaction:
            ledger = transaction.get_ledger()
            pause = TradingPause(None, None, reason, self._clock.now())
            transaction.put_ledger(replace(ledger, pauses=(*ledger.pauses, pause)))
            commit(transaction)

    def _account(self, trading_date: date, action_id: str) -> AccountSnapshot:
        recovery = self._storage.get_recovery()
        original_dates = [
            order.reference.order_date
            for observation in recovery.observations
            if observation.result
            for order in observation.result.orders
        ]
        if recovery.boundary is not None:
            original_dates.append(recovery.boundary.history_start)
        start = min(original_dates, default=trading_date)
        request = QueryRequest(
            trading_date,
            start if start < trading_date else None,
            trading_date if start < trading_date else None,
            f"{action_id}:positions",
        )
        account = self._terminal.account(
            trading_date, call=TerminalCall(current_deadline(self._clock).expires_at, request_id=f"{action_id}:account")
        )
        result = self._terminal.query(
            request,
            call=TerminalCall(current_deadline(self._clock).expires_at),
        )
        now = self._clock.now()
        valid = validate_query(result, request, self._terminal.account_id, now)
        if (
            account.account_id != self._terminal.account_id
            or account.trading_date != trading_date
            or not account.complete
            or account.available_cash is None
            or not account.available_cash.is_finite()
            or account.available_cash < 0
            or account.started_at.utcoffset() is None
            or account.completed_at.utcoffset() is None
            or not 0 <= (now - account.started_at).total_seconds() <= 5
            or not 0 <= (account.completed_at - account.started_at).total_seconds() <= 5
            or account.completed_at > now
            or result.account_id != account.account_id
            or result.order_date != trading_date
            or not valid
            or not {EvidenceKind.FUNDS, EvidenceKind.POSITIONS} <= {item.kind for item in result.coverage}
            or any(
                not item.complete
                or item.trading_date != trading_date
                or item.started_at.utcoffset() is None
                or item.completed_at.utcoffset() is None
                or not 0 <= (now - item.started_at).total_seconds() <= 5
                or not 0 <= (item.completed_at - item.started_at).total_seconds() <= 5
                or item.completed_at > now
                for item in result.coverage
                if item.kind in (EvidenceKind.FUNDS, EvidenceKind.POSITIONS)
            )
            or any(
                type(item.quantity) is not int or item.quantity < 0 or not 0 <= item.sellable_quantity <= item.quantity
                for item in result.positions
            )
        ):
            with self._storage.transaction() as transaction:
                state = transaction.get_recovery()
                observation = QueryObservation(request, now, result, "交易账户四类证据不完整或不新鲜。")
                transaction.put_recovery(replace(state, observations=(*state.observations, observation)))
                transaction.put_ledger(self._add_pause(transaction.get_ledger(), None, observation.error))
                commit(transaction)
            raise ContractViolation("最新账户资金及持仓证据不完整。")
        with self._storage.transaction() as transaction:
            state, ledger = transaction.get_recovery(), transaction.get_ledger()
            owned = {
                security: sum(item.quantity for item in ledger.holdings if item.security == security)
                for security in {item.security for item in ledger.holdings}
            }
            positions = {item.security: item.quantity for item in result.positions}
            differences = {
                security
                for security in set(owned) | set(positions)
                if owned.get(security, 0) != positions.get(security, 0)
            }
            if not result.orders and not result.fills and not differences:
                transaction.rollback()
                return replace(account, positions=result.positions)
            if state.boundary is not None or result.orders or result.fills or differences:
                state = observe_account(state, ledger, result, now, tasks=self._storage.tasks())
                state = replace(
                    state,
                    unresolved_stocks=tuple(
                        sorted(set(state.unresolved_stocks) | differences, key=lambda item: (item.exchange, item.code))
                    ),
                )
            for security in state.unresolved_stocks:
                ledger = self._add_pause(ledger, security, "账户外部委托、成交或份额尚未完整核对。")
            observation = QueryObservation(request, now, result)
            transaction.put_recovery(replace(state, observations=(*state.observations, observation)))
            transaction.put_ledger(ledger)
            commit(transaction)
        return replace(account, positions=result.positions)

    def _inputs(
        self, task: TaskProgress, market: InputMarket, ledger: Ledger, *, planned: BuyPlan | None = None
    ) -> tuple[BuyingInput, ...]:
        assert task.screening is not None
        values = []
        for item in task.screening.candidates:
            security = item.security
            opening = None
            quote = None
            rules = None
            reason = ""
            try:
                config = task.snapshot.configuration
                if task.screening.ordered is not None and security not in task.screening.ordered:
                    values.append(BuyingInput(security, reason="不在方案交付的买入候选中。"))
                    continue
                if (task.screening.ordered is None and config and config.sort != "source") or any(
                    factor.opening is not None for factor in item.factors
                ):
                    opening = market.opening(
                        OpeningRequest(security, task.context.trading_date), current_deadline(self._clock)
                    )
                    if (
                        opening.request != OpeningRequest(security, task.context.trading_date)
                        or opening.status != ResultStatus.AVAILABLE
                        or not opening.version
                        or opening.percent is None
                        or not opening.percent.is_finite()
                        or not opening.opening.usable
                        or not opening.preclose.usable
                        or not opening.evidence
                        or any(e.trading_date != task.context.trading_date for e in opening.evidence)
                        or not planned
                        and any(factor.opening != opening for factor in item.factors if factor.opening is not None)
                    ):
                        raise ContractViolation("开盘指标未确认或与因子版本不同。")
                if self._paused(ledger, security, task.context.pool_id):
                    raise ContractViolation("证券或账户已暂停。")
                if task.request.action == OperationAction.ORDER_RETRY and security != task.request.security:
                    values.append(BuyingInput(security, reason="人工重试仅处理原证券。"))
                    continue
                prior_orders = tuple(
                    order
                    for saved in self._storage.tasks()
                    if saved.context.batch_id == task.context.batch_id and saved.context.pool_id == task.context.pool_id
                    for order in saved.orders
                    if order.side == Side.BUY and order.plan.security == security
                )
                if (
                    planned is None
                    and any(
                        order.state in (OrderState.REJECTED, OrderState.CANCELLED_REMAINING) for order in prior_orders
                    )
                    and task.request.action != OperationAction.ORDER_RETRY
                ):
                    values.append(BuyingInput(security, reason="原买单已结束，须显式人工重试。"))
                    continue
                if planned is not None and planned.security != security:
                    values.append(BuyingInput(security, opening=opening))
                    continue
                quote = market.quote(
                    QuoteRequest(security, task.context.trading_date, (QuoteField.LAST, QuoteField.TRADING), 1),
                    current_deadline(self._clock),
                    refresh=True,
                )
                inputs = self._rule_inputs.get(security, task.context.trading_date)
                at = self._clock.now()
                request = RuleRequest(
                    security,
                    task.context.trading_date,
                    TradingAction.BUY,
                    at,
                    self._clock.monotonic(),
                    quote,
                    inputs,
                    planned.quantity if planned and planned.security == security else None,
                    planned.limit_price if planned and planned.security == security else None,
                )
                rules = self._market_rules.evaluate_trade(request)
                if (
                    rules.security != security
                    or rules.trading_date != task.context.trading_date
                    or not rules.data_valid
                    or not rules.inputs_sufficient
                    or not rules.applicable
                    or rules.phase is None
                    or rules.phase.pricing != "continuous"
                    or not rules.phase.can_send
                    or rules.evaluated_at != at
                    or rules.action != TradingAction.BUY
                    or not self._market.is_trading_date(task.context.trading_date)
                    or at.astimezone(BEIJING).date() != task.context.trading_date
                ):
                    raise ContractViolation("市场规则输入或日期不满足。")
                if planned and planned.security == security:
                    if not rules.allowed:
                        raise ContractViolation("固定计划不满足当前市场规则。")
                    self._check_acceptance(task, rules, security, at)
            # 缺失或失败的原生证据明确阻断，不能默认无 IPO/权息。
            except Exception:  # noqa: BLE001
                reason = "行情、规则原生证据、暂停或独立验收不足。"
            values.append(BuyingInput(security, quote, rules, opening, reason))
        return tuple(values)

    def _check_acceptance(
        self, task: TaskProgress, rules: MarketDecision, security: Security, at: datetime, side: Side = Side.BUY
    ) -> None:
        capabilities = self._terminal.capabilities()
        simulated = self._mode == ExecutionMode.SIMULATION
        if capabilities.account_id != self._terminal.account_id or rules.board is None:
            raise ContractViolation("验收账户或板块身份不符。")
        requirements = []
        for dependency in rules.dependencies:
            scope = AcceptanceScope(
                security.exchange,
                rules.board,
                task.context.trading_date,
                task.context.trading_date,
                dependency.date_basis,
                rules.rule_version,
                self._terminal.account_id,
            )
            requirements.append(
                AcceptanceRequirement(
                    ImplementationIdentity(dependency.source_id, dependency.implementation_version, simulated),
                    AcceptanceCapability.QUOTE,
                    scope,
                    True,
                    rules.data_valid,
                )
            )
        scope = AcceptanceScope(
            security.exchange,
            rules.board,
            task.context.trading_date,
            task.context.trading_date,
            "原生日期",
            rules.rule_version,
            self._terminal.account_id,
        )
        requirements.append(
            AcceptanceRequirement(
                ImplementationIdentity(rules.implementation_id, rules.rule_version, simulated),
                AcceptanceCapability.MARKET_RULES,
                scope,
                True,
                rules.applicable,
            )
        )
        for capability, feature in (
            (AcceptanceCapability.SUBMIT, TerminalFeature.BUY if side == Side.BUY else TerminalFeature.SELL),
            (AcceptanceCapability.QUERY, TerminalFeature.FUNDS),
            (AcceptanceCapability.QUERY, TerminalFeature.POSITIONS),
        ):
            availability = next((item for item in capabilities.features if item.feature == feature), None)
            requirements.append(
                AcceptanceRequirement(
                    ImplementationIdentity(capabilities.adapter_id, capabilities.adapter_version, simulated),
                    capability,
                    scope,
                    availability is not None and availability.supported,
                    availability is not None and availability.available,
                )
            )
        request = AcceptanceRequest(
            self._terminal.account_id,
            security,
            task.context.trading_date,
            AcceptanceAction.SUBMIT,
            at,
            tuple(requirements),
            rules,
        )
        decision = self._acceptance.evaluate(request)
        if (
            decision.account_id != request.account_id
            or decision.security != security
            or decision.trading_date != request.trading_date
            or decision.action != request.action
            or decision.rules != rules
            or not decision.allowed
            or tuple(check.requirement for check in decision.checks) != request.requirements
            or not all(check.accepted and check.supported and check.current_available for check in decision.checks)
            or self._mode == ExecutionMode.PRODUCTION
            and not decision.production_allowed
        ):
            raise ContractViolation("本次完整独立验收未通过。")

    def _order_task(self, task: TaskProgress, index: int, order: OrderProgress, status: TaskStatus) -> TaskProgress:
        orders = tuple(order if position == index else value for position, value in enumerate(task.orders))
        return replace(task, orders=orders, status=status, send_evidence=orders[0].send_evidence if orders else None)

    def _block_prepared(self, task: TaskProgress, index: int, message: str, *, remaining: bool = True) -> TaskProgress:
        orders = tuple(
            replace(order, status=TaskStatus.BLOCKED, message=message)
            if position == index or remaining and position > index
            else order
            for position, order in enumerate(task.orders)
        )
        blocked_ids = {order.order_id for order in orders if order.status == TaskStatus.BLOCKED}
        status = TaskStatus.REVIEW_REQUIRED if any(order.possibly_sent_at for order in orders) else TaskStatus.BLOCKED
        task = replace(task, orders=orders, status=status, message=message)
        with self._storage.transaction() as transaction:
            ledger = transaction.get_ledger()
            transaction.put_ledger(
                replace(
                    ledger,
                    reservations=tuple(value for value in ledger.reservations if value.order_id not in blocked_ids),
                    sell_reservations=tuple(
                        value for value in ledger.sell_reservations if value.order_id not in blocked_ids
                    ),
                )
            )
            transaction.put_task(task)
            commit(transaction)
        return task

    def _save(self, task: TaskProgress) -> TaskProgress:
        task = replace(task, updated_at=self._clock.now())
        with self._storage.transaction() as transaction:
            transaction.put_task(task)
            commit(transaction)
        return task

    def reconcile(self, task: TaskProgress) -> TaskProgress:
        """
        当前查询独立于原单日期；成功共同提交，失败保留原始观察和适用暂停。
        """
        if not task.orders:
            return task
        today = self._clock.now().astimezone(BEIJING).date()
        original_date = min(order.plan.context.trading_date for order in task.orders)
        request = QueryRequest(
            today,
            original_date if original_date < today else None,
            today if original_date < today else None,
            str(uuid4()),
        )
        result: QueryResult | None = None
        deadline = current_deadline(self._clock).expires_at
        try:
            self.check_terminal_acceptance(task, AcceptanceAction.QUERY)
            result = self._terminal.query(request, call=TerminalCall(deadline))
        # 查询失败仍须保留观察和暂停，不从异常文本推断安全未发送。
        except Exception:  # noqa: BLE001
            return self._failed_query(
                task, QueryObservation(request, self._clock.now(), result, "独立查询失败或验收不足。")
            )
        observation = QueryObservation(request, self._clock.now(), result)
        if not validate_query(result, request, self._terminal.account_id, self._clock.now()):
            return self._failed_query(task, replace(observation, error="当前账户四类证据不完整或不新鲜。"))
        try:
            with self._storage.transaction() as transaction:
                ledger = transaction.get_ledger()
                validate_fill_set(result, ledger)
                orders = []
                prepared = []
                for order in task.orders:
                    if order.status == TaskStatus.BLOCKED:
                        orders.append(order)
                        continue
                    order, fills = prepare_order(order, result, ledger, self._terminal.account_id, today)
                    orders.append(order)
                    prepared.append((order, fills))
                ledger = account_prepared_orders(ledger, tuple(prepared), self._portfolio, self._clock.now())
                status = (
                    TaskStatus.REVIEW_REQUIRED
                    if any(order.status == TaskStatus.REVIEW_REQUIRED for order in orders)
                    else TaskStatus.COMPLETED
                    if all(order.status in (TaskStatus.COMPLETED, TaskStatus.BLOCKED) for order in orders)
                    else TaskStatus.AWAITING_FILLS
                )
                task = replace(task, orders=tuple(orders), status=status, queries=(*task.queries, observation))
                ledger = self._observed_pauses(ledger, task, result)
                recovery = transaction.get_recovery()
                recovery = observe_account(recovery, ledger, result, self._clock.now(), tasks=self._storage.tasks())
                transaction.put_recovery(recovery)
                for security in recovery.unresolved_stocks:
                    ledger = self._add_pause(ledger, security, "账户观察与已证明数量存在未核对差异。")
                transaction.put_ledger(ledger)
                transaction.put_task(task)
                commit(transaction)
            return task
        except (ContractViolation, StorageUnavailable) as error:
            self._failed_query(task, replace(observation, error=str(error)))
            raise

    def _observed_pauses(self, ledger: Ledger, task: TaskProgress, result: QueryResult) -> Ledger:
        positions = {position.security: position.quantity for position in result.positions}
        for security in {item.security for item in ledger.holdings}:
            owned = sum(item.quantity for item in ledger.holdings if item.security == security)
            if positions.get(security, 0) < owned:
                ledger = self._add_pause(ledger, security, "完整持仓观察少于股池份额，保留原始查询待核对。")
        for order in task.orders:
            if order.status == TaskStatus.REVIEW_REQUIRED:
                ledger = self._add_pause(ledger, order.plan.security, "原单结果未决，保留预占待核对。")
        recovery = self._storage.get_recovery()
        if recovery.boundary is not None:
            observed = observe_account(recovery, ledger, result, self._clock.now(), tasks=self._storage.tasks())
            for security in observed.unresolved_stocks:
                ledger = self._add_pause(ledger, security, "账户观察与已证明数量存在未核对差异。")
        return ledger

    def _add_pause(self, ledger: Ledger, security: Security | None, reason: str) -> Ledger:
        if any(item.security == security and item.pool_id is None and item.reason == reason for item in ledger.pauses):
            return ledger
        return replace(ledger, pauses=(*ledger.pauses, TradingPause(security, None, reason, self._clock.now())))

    def _failed_query(self, task: TaskProgress, observation: QueryObservation) -> TaskProgress:
        with self._storage.transaction() as transaction:
            current = transaction.get_task(task.request.request_id)
            assert current is not None
            if not any(item.request.request_id == observation.request.request_id for item in current.queries):
                current = replace(current, queries=(*current.queries, observation))
            ledger = self._add_pause(transaction.get_ledger(), None, observation.error)
            recovery = transaction.get_recovery()
            if observation.result is not None and observation.result.account_id == self.account_id:
                recovery = observe_account(
                    recovery, ledger, observation.result, self._clock.now(), reliable=False, tasks=self._storage.tasks()
                )
                transaction.put_recovery(recovery)
            for order in current.orders:
                ledger = self._add_pause(ledger, order.plan.security, "查询未完成可靠核算，保留原单事实及预占。")
            transaction.put_ledger(ledger)
            transaction.put_task(current)
            commit(transaction)
            return current

    def check_terminal_acceptance(
        self, task: TaskProgress, action: AcceptanceAction, rules: MarketDecision | None = None
    ) -> None:
        """
        查询及撤单独立核验终端能力与验收，不借提交验收或模拟方式生产放行。
        """
        for order in task.orders:
            security = order.plan.security
            today = self._clock.now().astimezone(BEIJING).date()
            capabilities = self._terminal.capabilities()
            if capabilities.account_id != self._terminal.account_id:
                raise ContractViolation("终端账户与验收绑定不一致。")
            if order.board is None:
                raise ContractViolation("原委托缺少已确认板块，不能推测验收适用范围。")
            scope = AcceptanceScope(
                security.exchange,
                order.board,
                today,
                today,
                "原生日期",
                rules.rule_version if rules else "",
                self._terminal.account_id,
            )
            features = (
                (TerminalFeature.CANCEL,)
                if action == AcceptanceAction.CANCEL
                else (TerminalFeature.FUNDS, TerminalFeature.POSITIONS, TerminalFeature.ORDERS, TerminalFeature.FILLS)
            )
            requirements = []
            for feature in features:
                available = next((item for item in capabilities.features if item.feature == feature), None)
                requirements.append(
                    AcceptanceRequirement(
                        ImplementationIdentity(
                            capabilities.adapter_id,
                            capabilities.adapter_version,
                            self._mode == ExecutionMode.SIMULATION,
                        ),
                        AcceptanceCapability.CANCEL
                        if action == AcceptanceAction.CANCEL
                        else AcceptanceCapability.QUERY,
                        scope,
                        available is not None and available.supported,
                        available is not None and available.available,
                    )
                )
            if rules is not None:
                requirements.append(
                    AcceptanceRequirement(
                        ImplementationIdentity(
                            rules.implementation_id, rules.rule_version, self._mode == ExecutionMode.SIMULATION
                        ),
                        AcceptanceCapability.MARKET_RULES,
                        scope,
                        rules.applicable,
                        rules.allowed,
                    )
                )
            request = AcceptanceRequest(
                self._terminal.account_id,
                security,
                today,
                action,
                rules.evaluated_at if rules and rules.evaluated_at else self._clock.now(),
                tuple(requirements),
                rules,
            )
            decision = self._acceptance.evaluate(request)
            if (
                decision.account_id != request.account_id
                or decision.security != security
                or decision.trading_date != today
                or decision.action != action
                or decision.rules != rules
                or not decision.allowed
                or tuple(item.requirement for item in decision.checks) != request.requirements
                or not all(item.accepted and item.supported and item.current_available for item in decision.checks)
                or self._mode == ExecutionMode.PRODUCTION
                and not decision.production_allowed
            ):
                raise ContractViolation("本次查询或撤单的独立验收不足。")

    def cancel(self, task: TaskProgress, order_id: str, action_id: str) -> TaskProgress:
        """
        同一总截止预算内先可靠保存动作和暂停，再经共同发送闸门调用一次终端。
        """
        self.observe_calendar_conflicts()
        if self._time_safety is not None and not self._time_safety.check():
            raise ContractViolation("时间或日历持续暂停，不能撤单，请明确核对恢复。")
        if not action_id:
            raise RequestConflict("撤单动作身份不能为空。")
        for saved in self._storage.tasks():
            for order in saved.orders:
                if any(action.request.action_id == action_id for action in order.cancel_actions):
                    if saved.request != task.request or order.order_id != order_id:
                        raise RequestConflict("撤单动作身份已绑定其他原单。")
                    return saved
        index = next((i for i, order in enumerate(task.orders) if order.order_id == order_id), None)
        if index is None:
            raise RequestConflict("原委托不存在。")
        order = task.orders[index]
        reference = order.send_evidence.reference if order.send_evidence else None
        if (
            reference is None
            or reference.account_id != self._terminal.account_id
            or not reference.contract_number
            or (reference.order_date != order.plan.context.trading_date)
            or order.state in (OrderState.FILLED, OrderState.CANCELLED_REMAINING, OrderState.REJECTED)
        ):
            raise ContractViolation("原单身份不完整或已可靠终结，不能发送撤单。")
        if order.cancel_actions and order.cancel_actions[-1].state not in (CancelState.NOT_SENT, CancelState.REJECTED):
            raise ContractViolation("已有未决撤单，禁止重复发送。")
        deadline = current_deadline(self._clock).expires_at
        today = self._clock.now().astimezone(BEIJING).date()
        at = self._clock.now()
        rules = self._market_rules.evaluate_trade(
            RuleRequest(
                order.plan.security,
                today,
                TradingAction.CANCEL,
                at,
                self._clock.monotonic(),
                None,
                self._rule_inputs.get(order.plan.security, today),
            )
        )
        if (
            rules.security != order.plan.security
            or rules.trading_date != today
            or rules.action != TradingAction.CANCEL
            or rules.evaluated_at != at
            or not rules.allowed
            or not rules.applicable
            or rules.board != order.board
            or rules.phase is None
            or not rules.phase.can_cancel
        ):
            raise ContractViolation("当前市场阶段不允许撤单。")
        self.check_terminal_acceptance(replace(task, orders=(order,)), AcceptanceAction.CANCEL, rules)
        request = CancelRequest(
            action_id, reference, order.plan.security, order.side, order.plan.quantity, order.plan.limit_price
        )
        action = CancelAction(request, self._clock.now())
        if self._time_safety is not None and not self._time_safety.check():
            raise ContractViolation("撤单复核期间时间跳变，暂停本次撤单。")
        with self._storage.transaction() as transaction:
            if transaction.get_task(task.request.request_id) != task or self._clock.monotonic() >= deadline:
                raise ContractViolation("撤单前原单事实已变化或总截止预算已耗尽。")
            order = replace(order, cancel_actions=(*order.cancel_actions, action))
            task = self._order_task(task, index, order, task.status)
            transaction.put_task(task)
            transaction.put_ledger(
                self._add_pause(transaction.get_ledger(), order.plan.security, "撤单可能发送，余量等待可靠原单终态。")
            )
            commit(transaction)
        if self._clock.monotonic() >= deadline or not self._send_gate.release():
            return task
        if self._time_safety is not None and not self._time_safety.check():
            return task
        try:
            receipt = self._terminal.cancel(request, call=TerminalCall(deadline, self._send_gate))
        # 已可靠记录可能发送；任意终端异常都不能证明撤单安全未发。
        except Exception:  # noqa: BLE001
            receipt = SendEvidence(SendStatus.UNKNOWN, reference, "撤单结果未知，保留预占与暂停。")
        state = CancelState(receipt.status.value) if receipt.reference == reference else CancelState.UNKNOWN
        action = replace(action, receipt=receipt, state=state)
        order = replace(order, cancel_actions=(*order.cancel_actions[:-1], action))
        return self._save(self._order_task(task, index, order, task.status))

    def save_late_evidence(self, request_id: str, evidence: LateEvidence) -> TaskProgress:
        """
        保存迟到原始证据及未决暂停，为装配托管准备持久入口；不在此自动核算。
        """
        with self._storage.transaction() as transaction:
            task = transaction.get_task(request_id)
            if task is None:
                raise RequestConflict("迟到证据对应的任务不存在。")
            valid_ids = {order.order_id for order in task.orders}
            if evidence.operation == "cancel":
                valid_ids = {action.request.action_id for order in task.orders for action in order.cancel_actions}
            elif evidence.operation == "query":
                valid_ids = {item.request.request_id for item in task.queries} | set(account_query_ids(task))
            elif evidence.operation != "submit":
                raise RequestConflict("迟到证据动作类型未知。")
            if evidence.request_id not in valid_ids:
                raise RequestConflict("迟到证据未绑定已保存动作。")
            if evidence in task.late_evidence:
                return task
            if any(
                item.operation == evidence.operation and item.request_id == evidence.request_id
                for item in task.late_evidence
            ):
                raise RequestConflict("同一迟到动作证据冲突。")
            valid = False
            if evidence.operation == "query" and isinstance(evidence.evidence, QueryResult):
                original = next(
                    (item.request for item in task.queries if item.request.request_id == evidence.request_id),
                    QueryRequest(task.context.trading_date, request_id=evidence.request_id),
                )
                valid = validate_query(evidence.evidence, original, self.account_id, self._clock.now())
            elif isinstance(evidence.evidence, SendEvidence):
                original_order = next(
                    order
                    for order in task.orders
                    if order.order_id == evidence.request_id
                    or any(action.request.action_id == evidence.request_id for action in order.cancel_actions)
                )
                reference = evidence.evidence.reference
                valid = (
                    reference is not None
                    and reference.account_id == self.account_id
                    and reference.order_date == original_order.plan.context.trading_date
                    and bool(reference.contract_number)
                    and (
                        original_order.send_evidence is None
                        or original_order.send_evidence.reference is None
                        or reference == original_order.send_evidence.reference
                    )
                )
            task = replace(
                task,
                late_evidence=(*task.late_evidence, evidence),
                message="迟到原动作证据已重验，仅供核对、不续发。"
                if valid
                else "迟到原动作证据有效性不足，保留原事实待核对。",
            )
            transaction.put_task(task)
            transaction.put_ledger(self._add_pause(transaction.get_ledger(), None, "迟到证据已保存，等待可靠核对。"))
            commit(transaction)
            return task
