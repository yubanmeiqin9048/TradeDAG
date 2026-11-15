"""
显式重启恢复，保留可能发送、原单与撤单事实，关闭双侧自动授权。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta, timezone
from decimal import Decimal

from contracts.common import Clock, Security, Side
from contracts.core import OrderState, QueryObservation, TaskStatus
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.portfolio import Ledger, Portfolio, TradingPause
from contracts.recovery import (
    AccountQueryScope,
    AutomaticAuthorization,
    ExternalReconciliation,
    ManualReconciliation,
    ReconciliationAudit,
    ReconciliationRequest,
    ReconciliationStatus,
    RecoveryState,
    ResumeRequest,
)
from contracts.storage import CommitOutcome, Storage
from contracts.terminal import ExternalOrderReference, FillEvidence, OrderEvidence, OrderStatus, SendStatus
from core.reconciliation import (
    history_covers,
    observe_account,
    prepare_order,
    validate_external_fill,
    validate_fill_set,
    validate_query,
)

BEIJING = timezone(timedelta(hours=8))


def pause(ledger: Ledger, security: Security | None, reason: str, clock: Clock, pool_id: str | None = None) -> Ledger:
    """
    追加可定位的持久暂停，相同范围原因幂等。
    """
    if any(item.security == security and item.pool_id == pool_id and item.reason == reason for item in ledger.pauses):
        return ledger
    return replace(ledger, pauses=(*ledger.pauses, TradingPause(security, pool_id, reason, clock.now())))


def prepare_recovery(storage: Storage, clock: Clock, account_id: str) -> RecoveryState:
    """
    显式恢复新格式；仅确认未跨发送点的动作清预占，旧队列不补跑。
    """
    tasks = storage.tasks()
    with storage.transaction() as transaction:
        state = transaction.get_recovery()
        if state.account_id and state.account_id != account_id:
            raise ContractViolation("恢复记录与当前绑定账户不一致。")
        state = replace(
            state,
            account_id=account_id,
            authorization=AutomaticAuthorization(
                replace(
                    state.authorization.buy,
                    enabled=False,
                    generation=state.authorization.buy.generation + int(state.authorization.buy.enabled),
                ),
                replace(
                    state.authorization.sell,
                    enabled=False,
                    generation=state.authorization.sell.generation + int(state.authorization.sell.enabled),
                ),
            ),
        )
        for snapshot in transaction.configurations():
            if snapshot.trading_enabled:
                transaction.put_configuration(
                    replace(
                        snapshot, trading_enabled=False, authorization_generation=snapshot.authorization_generation + 1
                    )
                )
        ledger = transaction.get_ledger()
        not_sent: set[str] = set()
        known_orders: set[str] = set()
        for saved in tasks:
            task = transaction.get_task(saved.request.request_id)
            assert task is not None
            orders = []
            for order in task.orders:
                known_orders.add(order.order_id)
                receipt = order.send_evidence
                known_fills = tuple(
                    item for item in ledger.fills if item.reference == (receipt.reference if receipt else None)
                )
                certain = (
                    order.state in (OrderState.PENDING, OrderState.SUBMITTING, OrderState.UNKNOWN)
                    and not order.cancel_actions
                    and not known_fills
                    and order.order_evidence is None
                    and (
                        receipt is None
                        and order.possibly_sent_at is None
                        or receipt is not None
                        and receipt.status == SendStatus.NOT_SENT
                    )
                )
                if certain:
                    not_sent.add(order.order_id)
                    order = replace(order, status=TaskStatus.BLOCKED, message="重启已中断确认未发送的动作，不补跑。")
                elif order.state not in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED_REMAINING):
                    order = replace(
                        order,
                        status=TaskStatus.REVIEW_REQUIRED,
                        state=OrderState.UNKNOWN
                        if order.state in (OrderState.PENDING, OrderState.SUBMITTING)
                        else order.state,
                        message="重启保留可能发送与已知原单事实，等待核对。",
                    )
                    ledger = pause(ledger, order.plan.security, "重启原单未决，保留预占。", clock)
                orders.append(order)
            if task.status in (TaskStatus.QUEUED, TaskStatus.PREPARED, TaskStatus.POSSIBLY_SENT) or orders:
                status = (
                    TaskStatus.REVIEW_REQUIRED
                    if any(item.status == TaskStatus.REVIEW_REQUIRED for item in orders)
                    else TaskStatus.BLOCKED
                    if not orders or all(item.status == TaskStatus.BLOCKED for item in orders)
                    else task.status
                )
                transaction.put_task(
                    replace(task, orders=tuple(orders), status=status, message="重启恢复已记录；旧请求不自动补跑。")
                )
        ledger = replace(
            ledger, reservations=tuple(item for item in ledger.reservations if item.order_id not in not_sent)
        )
        if any(item.order_id not in known_orders for item in ledger.reservations):
            ledger = pause(ledger, None, "存在无法确认未发送的孤立预占，等待全账户核对。", clock)
        transaction.put_ledger(ledger)
        transaction.put_recovery(state)
        if transaction.commit() != CommitOutcome.COMMITTED:
            raise StorageUnavailable("重启恢复提交失败或无法确认，不能恢复交易。")
        return state


class RecoveryService:
    """
    人工与外部核对编排；终端查询在事务外，核算失败的风险另行可靠保存。
    """

    def __init__(
        self,
        storage: Storage,
        clock: Clock,
        portfolio: Portfolio,
        account_id: str,
        query: Callable[[AccountQueryScope, date], QueryObservation],
    ) -> None:
        self._storage = storage
        self._clock = clock
        self._portfolio = portfolio
        self._account_id = account_id
        self._query = query

    def _saved(self, request: ReconciliationRequest) -> ReconciliationAudit | None:
        if not request.request_id.strip():
            raise RequestConflict("核对请求标识不能为空。")
        for audit in self._storage.get_recovery().audits:
            if audit.request.request_id == request.request_id:
                if audit.request != request:
                    raise RequestConflict("同一核对请求标识已绑定其他证据。")
                return audit
        return None

    def _persist(self, state: RecoveryState, ledger: Ledger) -> None:
        with self._storage.transaction() as transaction:
            transaction.put_recovery(state)
            transaction.put_ledger(ledger)
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("核对观察与审计提交失败或无法确认，暂停保持待处理。")

    def _risk(
        self,
        request: ReconciliationRequest,
        scope: str,
        security: Security | None,
        observation: QueryObservation | None,
        message: str,
    ) -> ReconciliationAudit:
        state = self._storage.get_recovery()
        previous = self._saved(request)
        if previous:
            return previous
        ledger = self._storage.get_ledger()
        result = observation.result if observation else None
        reliable = bool(
            observation
            and result
            and not observation.error
            and validate_query(result, observation.request, self._account_id, self._clock.now())
        )
        if result is not None and result.account_id == self._account_id:
            state = observe_account(state, ledger, result, self._clock.now(), reliable=reliable)
        unresolved = set(state.unresolved_stocks)
        if security and not isinstance(request, ResumeRequest):
            unresolved.add(security)
        state = replace(state, unresolved_stocks=tuple(sorted(unresolved, key=lambda item: (item.exchange, item.code))))
        ledger = pause(ledger, security, "核对失败，风险观察等待完整证据。", self._clock)
        for unresolved_security in state.unresolved_stocks:
            ledger = pause(ledger, unresolved_security, "账户观察与已证明数量存在未核对差异。", self._clock)
        if observation is not None and not reliable or security is None:
            ledger = pause(ledger, None, "查询整体不可用或账户证据不完整，等待全账户核对。", self._clock)
        audit = ReconciliationAudit(
            request, scope, ReconciliationStatus.FAILED, message, self._clock.now(), observation
        )
        state = replace(
            state,
            audits=(*state.audits, audit),
            observations=(*state.observations, observation) if observation else state.observations,
        )
        self._persist(state, ledger)
        return audit

    def query_account(self, scope: AccountQueryScope) -> RecoveryState:
        """
        观察当前完整账户与首次历史边界，数量匹配不会清除旧差异。
        """
        state = self._storage.get_recovery()
        observation = self._query(scope, state.boundary.history_start if state.boundary else self._clock.now().date())
        ledger = self._storage.get_ledger()
        if observation.result is None or observation.error:
            ledger = pause(ledger, None, "账户查询不可用，保留原观察与全账户暂停。", self._clock)
            if observation.result is not None and observation.result.account_id == self._account_id:
                state = observe_account(state, ledger, observation.result, self._clock.now(), reliable=False)
        else:
            state = observe_account(state, ledger, observation.result, self._clock.now())
            for security in state.unresolved_stocks:
                ledger = pause(ledger, security, "账户观察与已证明数量存在未核对差异。", self._clock)
        state = replace(
            state,
            observations=(*state.observations, observation),
            query_scopes=tuple(item for item in state.query_scopes if item.security != scope.security) + (scope,),
        )
        self._persist(state, ledger)
        return state

    def reconcile_external(self, request: ExternalReconciliation) -> ReconciliationAudit:
        """
        按真实逐笔确认外部归属，实际成交日先验证卖出再加买入，成功也继续暂停。
        """
        previous = self._saved(request)
        if previous:
            return previous
        state = self._storage.get_recovery()
        security = next((item.security for item in state.quantities if item.security.code == request.stock_code), None)
        scope = f"stock:{request.stock_code}"
        observation: QueryObservation | None = None
        try:
            if security is None:
                raise ContractViolation("证券尚无可靠账户观察，请先查询已确认市场范围。")
            # 日常核对复用最近已确认的查询板块，不按代码猜测。
            board = next(
                (
                    order.board
                    for task in self._storage.tasks()
                    for order in task.orders
                    if order.plan.security == security and order.board is not None
                ),
                None,
            )
            if board is None:
                board = next((item.board for item in state.query_scopes if item.security == security), None)
            if board is None:
                raise ContractViolation("证券查询缺少已确认板块。")
            observation = self._query(AccountQueryScope(security, board), request.history_start)
            result = observation.result
            if result is None or observation.error:
                raise ContractViolation("外部核对所需当前账户查询不可用。")
            today = self._clock.now().astimezone(BEIJING).date()
            boundary = state.boundary
            if (
                boundary is None
                or not boundary.trusted
                or request.history_start != boundary.history_start
                or request.history_end != today
                or not request.source.strip()
                or not request.external_fills
                or not history_covers(result, boundary.history_start, today)
                or any(source.status != ReconciliationStatus.PASSED for source in state.sources)
            ):
                raise ContractViolation("首次边界不可信、恢复未完成或完整历史范围不足，不能认领外部成交。")
            real: dict[tuple[str, object, str], FillEvidence] = {}
            for fill in result.fills:
                validate_external_fill(fill, self._account_id, today)
                key = (fill.reference.account_id, fill.fill_date, fill.fill_id)
                if key in real:
                    raise ContractViolation("终端逐笔成交身份重复。")
                real[key] = fill
            for known in (*boundary.reflected_fills, *state.external_fills, *state.system_fills):
                if real.get((known.reference.account_id, known.fill_date, known.fill_id)) != known:
                    raise ContractViolation("已核验或首次已反映成交在完整历史中缺失或被改写。")
            submitted = []
            for item in request.external_fills:
                if item.stock_code != security.code or item.ownership != "account_external":
                    raise ContractViolation("外部核对证券或归属无效，不能接管股池份额。")
                submitted.append(
                    FillEvidence(
                        ExternalOrderReference(self._account_id, item.original_order_date, item.contract_no),
                        item.trading_date,
                        item.trade_id,
                        security,
                        item.side,
                        item.quantity,
                        item.amount_yuan,
                        item.fee_yuan,
                    )
                )
            keys = {(item.reference.account_id, item.fill_date, item.fill_id) for item in submitted}
            if len(keys) != len(submitted) or any(
                real.get((item.reference.account_id, item.fill_date, item.fill_id)) != item for item in submitted
            ):
                raise ContractViolation("外部声明与终端真实逐笔不一致或身份重复。")
            system_refs = {
                order.reconciled_reference or (order.send_evidence.reference if order.send_evidence else None)
                for task in self._storage.tasks()
                for order in task.orders
                if order.reconciled_reference or order.send_evidence and order.send_evidence.reference
            }
            if any(item.reference in system_refs for item in submitted):
                raise ContractViolation("系统委托成交不能改归外部。")
            reflected_keys = {
                (item.reference.account_id, item.fill_date, item.fill_id) for item in boundary.reflected_fills
            }
            external_keys = {(item.reference.account_id, item.fill_date, item.fill_id) for item in state.external_fills}
            required = {
                key
                for key, item in real.items()
                if item.security == security
                and item.reference not in system_refs
                and key not in reflected_keys | external_keys
            }
            if not required <= keys or any(key in reflected_keys for key in keys):
                raise ContractViolation("存在未确认外部逐笔或重复认领首次已反映成交。")
            fresh = tuple(
                item
                for item in submitted
                if (item.reference.account_id, item.fill_date, item.fill_id) not in external_keys
            )
            current = next(item for item in state.quantities if item.security == security)
            balance = current.initial_external_quantity
            all_external = tuple(item for item in state.external_fills if item.security == security) + fresh
            for day in sorted({item.fill_date for item in all_external}):
                sells = sum(item.quantity for item in all_external if item.fill_date == day and item.side == Side.SELL)
                buys = sum(item.quantity for item in all_external if item.fill_date == day and item.side == Side.BUY)
                if sells > balance:
                    raise ContractViolation("当日外卖超过此前外部份额，不能借当日或未来买入及股池份额覆盖。")
                balance += buys - sells
            state = observe_account(state, self._storage.get_ledger(), result, self._clock.now())
            delta = balance - current.external_quantity
            quantities = tuple(
                replace(item, external_quantity=balance, expected_quantity=item.expected_quantity + delta)
                if item.security == security
                else item
                for item in state.quantities
            )
            reconciled = next(item for item in quantities if item.security == security)
            if reconciled.observed_quantity != reconciled.expected_quantity:
                raise ContractViolation("逐笔外部核对后仍有账户数量残差。")
            audit = ReconciliationAudit(
                request,
                scope,
                ReconciliationStatus.PASSED,
                "外部成交已核对，仍须单独恢复范围。",
                self._clock.now(),
                observation,
            )
            state = replace(
                state,
                quantities=quantities,
                external_fills=(*state.external_fills, *fresh),
                unresolved_stocks=tuple(item for item in state.unresolved_stocks if item != security),
                observations=(*state.observations, observation),
                audits=(*state.audits, audit),
            )
            ledger = pause(self._storage.get_ledger(), security, "外部核对完成，等待单独恢复。", self._clock)
            self._persist(state, ledger)
            return audit
        except (ContractViolation, StorageUnavailable) as error:
            return self._risk(request, scope, security, observation, str(error))

    def reconcile_manual(self, request: ManualReconciliation) -> ReconciliationAudit:
        """
        当前终端真实证据优先；人工只填不足，逐笔与核后归属共用普通查询核算事务。
        """
        previous = self._saved(request)
        if previous:
            return previous
        scope = "account"
        security: Security | None = None
        observation: QueryObservation | None = None
        try:
            task = next(
                (
                    task
                    for task in self._storage.tasks()
                    if any(order.order_id == request.order_id for order in task.orders)
                ),
                None,
            )
            if task is None:
                raise ContractViolation("人工核对原委托不存在。")
            original = next(order for order in task.orders if order.order_id == request.order_id)
            security = original.plan.security
            scope = f"stock:{security.code}"
            reference = ExternalOrderReference(self._account_id, request.trading_date, request.contract_no)
            known_reference = original.reconciled_reference or (
                original.send_evidence.reference if original.send_evidence else None
            )
            today = self._clock.now().astimezone(BEIJING).date()
            if (
                not request.contract_no
                or request.trading_date != original.plan.context.trading_date
                or request.pool_id != original.plan.context.pool_id
                or original.board is None
                or known_reference is not None
                and known_reference != reference
                or request.final_status not in ("filled", "cancelled", "rejected")
                or not request.source.strip()
                or type(request.filled_quantity) is not int
                or not 0 <= request.filled_quantity <= original.plan.quantity
                or type(request.pool_quantity) is not int
                or request.pool_quantity < 0
            ):
                raise ContractViolation("人工核对原引用、股池、终态、数量或来源说明无效。")
            if any(item.reference == reference for item in self._storage.get_recovery().external_fills) or any(
                (item.reconciled_reference or (item.send_evidence.reference if item.send_evidence else None))
                == reference
                for saved in self._storage.tasks()
                for item in saved.orders
                if item.order_id != original.order_id
            ):
                raise ContractViolation("原引用已归属其他系统委托或已核验外部成交，不能改归本股池。")
            fills = tuple(
                FillEvidence(
                    reference,
                    item.trading_date,
                    item.trade_id,
                    security,
                    original.side,
                    item.quantity,
                    item.amount_yuan,
                    item.fee_yuan,
                )
                for item in request.fills
            )
            for fill in fills:
                validate_external_fill(fill, self._account_id, today)
            if (
                len({(item.fill_date, item.fill_id) for item in fills}) != len(fills)
                or sum(item.quantity for item in fills) != request.filled_quantity
                or sum((item.amount for item in fills), Decimal(0)) != request.filled_amount_yuan
                or sum((item.fee for item in fills if item.fee is not None), Decimal(0)) != request.filled_fee_yuan
            ):
                raise ContractViolation("人工累计数量、金额或实际费用与逐笔明细不一致。")
            status = {
                "filled": OrderStatus.FILLED,
                "cancelled": OrderStatus.CANCELLED,
                "rejected": OrderStatus.REJECTED,
            }[request.final_status]
            evidence = OrderEvidence(
                reference,
                security,
                original.side,
                original.plan.quantity,
                original.plan.limit_price,
                request.filled_quantity,
                request.filled_amount_yuan,
                request.final_status == "filled",
                status,
                original.plan.quantity - request.filled_quantity if status == OrderStatus.CANCELLED else 0,
            )
            observation = self._query(AccountQueryScope(security, original.board), request.trading_date)
            result = observation.result
            if result is None or observation.error:
                raise ContractViolation("人工核对必须取得当前完整账户证据，查询失败不能替代核对。")
            known_fills = {
                (item.reference.account_id, item.fill_date, item.fill_id): item
                for item in self._storage.get_ledger().fills
                if item.reference == reference
            }
            for item in result.fills:
                if item.reference == reference:
                    validate_external_fill(item, self._account_id, today)
                    key = (item.reference.account_id, item.fill_date, item.fill_id)
                    if key in known_fills and known_fills[key] != item:
                        raise ContractViolation("真实终端成交与已知逐笔冲突。")
                    known_fills[key] = item
            declared = {(item.reference.account_id, item.fill_date, item.fill_id): item for item in fills}
            if any(declared.get(key) != item for key, item in known_fills.items()):
                raise ContractViolation("人工证据不能减少或覆盖真实终端与已核算成交。")
            terminal_orders = tuple(item for item in result.orders if item.reference == reference)
            if terminal_orders:
                terminal_order = terminal_orders[0]
                if any(item != terminal_order for item in terminal_orders):
                    raise ContractViolation("真实终端原单证据冲突。")
                prepare_order(
                    replace(original, reconciled_reference=reference),
                    result,
                    self._storage.get_ledger(),
                    self._account_id,
                    today,
                )
                if (
                    terminal_order.status != OrderStatus.UNKNOWN
                    and terminal_order != evidence
                    or terminal_order.filled_quantity > evidence.filled_quantity
                    or terminal_order.filled_amount > evidence.filled_amount
                ):
                    raise ContractViolation("人工终态或累计不能覆盖当前可靠终端事实。")
            combined = replace(
                result,
                orders=tuple(item for item in result.orders if item.reference != reference) + (evidence,),
                fills=tuple(item for item in result.fills if item.reference != reference) + fills,
            )
            with self._storage.transaction() as transaction:
                ledger = transaction.get_ledger()
                state = transaction.get_recovery()
                validate_fill_set(combined, ledger)
                orders = []
                prepared = []
                for item in task.orders:
                    if item.order_id == original.order_id:
                        item = replace(item, reconciled_reference=reference)
                    if item.status == TaskStatus.BLOCKED and item.order_id != original.order_id:
                        orders.append(item)
                        continue
                    updated, fresh = prepare_order(
                        item,
                        combined,
                        ledger,
                        self._account_id,
                        today,
                        manual_history=item.order_id == original.order_id,
                    )
                    orders.append(updated)
                    prepared.append((updated, fresh))
                for item, fresh in prepared:
                    for fill in fresh:
                        ledger = self._portfolio.account_fill(ledger, item.plan, item.order_id, fill)
                        ledger = replace(ledger, fills=(*ledger.fills, fill))
                    if item.status == TaskStatus.COMPLETED:
                        ledger = replace(
                            ledger,
                            reservations=tuple(
                                value for value in ledger.reservations if value.order_id != item.order_id
                            ),
                        )
                quantity = sum(
                    item.quantity
                    for item in ledger.holdings
                    if item.pool_id == request.pool_id and item.security == security
                )
                actual = next((item.quantity for item in result.positions if item.security == security), 0)
                if quantity != request.pool_quantity or actual < sum(
                    item.quantity for item in ledger.holdings if item.security == security
                ):
                    raise ContractViolation("核后股池数量或账户真实数量与人工归属不一致。")
                if state.boundary is not None:
                    was_unresolved = security in state.unresolved_stocks
                    state = observe_account(state, ledger, result, self._clock.now())
                    current = next(item for item in state.quantities if item.security == security)
                    if current.expected_quantity != current.observed_quantity:
                        raise ContractViolation("原单核对后仍存在未核对账户差异。")
                    # 仅清除由本次原单逐笔完整解释的差异；既有外部差异须另核对。
                    before_quantity = next(
                        (item for item in transaction.get_recovery().quantities if item.security == security), None
                    )
                    if not was_unresolved and before_quantity is not None:
                        state = replace(
                            state, unresolved_stocks=tuple(item for item in state.unresolved_stocks if item != security)
                        )
                ledger = pause(ledger, security, "人工原单核对完成，等待单独恢复。", self._clock)
                audit = ReconciliationAudit(
                    request,
                    scope,
                    ReconciliationStatus.PASSED,
                    "原单逐笔核对已完成，仍须单独恢复范围。",
                    self._clock.now(),
                    observation,
                )
                state = replace(state, audits=(*state.audits, audit), observations=(*state.observations, observation))
                updated_task = replace(
                    task,
                    orders=tuple(orders),
                    queries=(*task.queries, observation),
                    status=TaskStatus.COMPLETED
                    if all(item.status in (TaskStatus.COMPLETED, TaskStatus.BLOCKED) for item in orders)
                    else TaskStatus.REVIEW_REQUIRED,
                )
                transaction.put_task(updated_task)
                transaction.put_ledger(ledger)
                transaction.put_recovery(state)
                if transaction.commit() != CommitOutcome.COMMITTED:
                    raise StorageUnavailable("人工核对核算提交失败或无法确认。")
            return audit
        except (ContractViolation, StorageUnavailable) as error:
            return self._risk(request, scope, security, observation, str(error))

    def resume(self, request: ResumeRequest) -> ReconciliationAudit:
        """
        检查新鲜账户与未决范围后只解除指定暂停，不发送且不修改自动授权。
        """
        previous = self._saved(request)
        if previous:
            return previous
        state = self._storage.get_recovery()
        security: Security | None = None
        observation: QueryObservation | None = None
        try:
            pieces = request.scope.split(":")
            pool_id = pieces[1] if len(pieces) == 3 and pieces[0] == "sell" else None
            if request.scope != "account":
                code = pieces[-1]
                if not (len(pieces) == 2 and pieces[0] == "stock" or pool_id):
                    raise ContractViolation("恢复范围必须为 account、stock:代码或 sell:股池:代码。")
                security = next((item.security for item in state.quantities if item.security.code == code), None)
                if security is None:
                    raise ContractViolation("恢复证券没有可靠观察。")
            tasks = self._storage.tasks()
            order = next(
                (
                    order
                    for task in tasks
                    for order in task.orders
                    if (security is None or order.plan.security == security) and order.board is not None
                ),
                None,
            )
            query_scope = (
                AccountQueryScope(order.plan.security, order.board)
                if order is not None and order.board is not None
                else next((item for item in state.query_scopes if security is None or item.security == security), None)
            )
            if query_scope is None:
                raise ContractViolation("恢复查询缺少已确认市场范围。")
            observation = self._query(
                query_scope,
                state.boundary.history_start if state.boundary else self._clock.now().date(),
            )
            if observation.result is None or observation.error:
                raise ContractViolation("恢复查询整体不可用。")
            state = observe_account(state, self._storage.get_ledger(), observation.result, self._clock.now())
            ledger = self._storage.get_ledger()
            boundary = state.boundary
            today = self._clock.now().astimezone(BEIJING).date()
            if boundary is None or not history_covers(observation.result, boundary.history_start, today):
                raise ContractViolation("恢复缺少从首次边界至今日的完整历史。")
            known = {
                (item.reference.account_id, item.fill_date, item.fill_id): item
                for item in (*boundary.reflected_fills, *state.system_fills, *state.external_fills)
            }
            real = {}
            for fill in observation.result.fills:
                validate_external_fill(fill, self._account_id, today)
                key = (fill.reference.account_id, fill.fill_date, fill.fill_id)
                if key in real or key in known and known[key] != fill:
                    raise ContractViolation("恢复历史成交重复或已核验身份冲突。")
                real[key] = fill
            relevant = lambda fill: security is None or fill.security == security
            if any(real.get(key) != fill for key, fill in known.items() if relevant(fill)) or any(
                key not in known for key, fill in real.items() if relevant(fill)
            ):
                raise ContractViolation("恢复仍有缺失或未归属的真实逐笔成交。")
            if (
                security is not None
                and any(item.security is None for item in ledger.pauses)
                or any(item == security or security is None for item in state.unresolved_stocks)
                or state.boundary is None
                or not state.boundary.trusted
                or any(source.status != ReconciliationStatus.PASSED for source in state.sources)
                or any(
                    order.state not in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED_REMAINING)
                    and order.status != TaskStatus.BLOCKED
                    for task in tasks
                    for order in task.orders
                    if security is None or order.plan.security == security
                )
                or any(
                    item.observed_quantity != item.expected_quantity
                    for item in state.quantities
                    if security is None or item.security == security
                )
            ):
                raise ContractViolation("存在全账户暂停、未决原单、未完成恢复或未核对差异，不能解除范围。")
            ledger = replace(
                ledger,
                pauses=tuple(
                    item for item in ledger.pauses if not (item.security == security and item.pool_id == pool_id)
                ),
            )
            audit = ReconciliationAudit(
                request,
                request.scope,
                ReconciliationStatus.PASSED,
                "指定范围已恢复，自动买卖仍保持原授权状态。",
                self._clock.now(),
                observation,
            )
            self._persist(
                replace(state, observations=(*state.observations, observation), audits=(*state.audits, audit)), ledger
            )
            return audit
        except (ContractViolation, StorageUnavailable) as error:
            return self._risk(request, request.scope, security, observation, str(error))
