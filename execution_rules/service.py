"""
单账户执行服务。提交前写入稳定原单；只有确认提交成功的调用者可以跨终端发送点。
"""

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlite3 import DatabaseError
from threading import Lock
from typing import Protocol
from uuid import uuid4

from app.plugin_api.terminal import BeforeSendError
from contracts.common import Clock, Problem, Rejected
from contracts.data import MarketData, Quote, SecurityFacts
from contracts.execution import (
    Batch,
    Order,
    OrderEvidence,
    OrderSummary,
    Plan,
    PlanCancellationConflict,
    PlanningSkip,
    TradingTerminal,
)
from contracts.ledger import AccountResources, Ledger
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workflows import WorkflowGate
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn
from storage.account_state import resource_revision
from storage.execution import (
    ExecutionStore,
    OrderOrigin,
    PlanStatus,
    ReconciliationStatus,
    SendState,
)

from .evidence import apply_evidence
from .planning import EXPIRED_REASON, PLANNED_REASON, Planner
from .rules import BEIJING, cancellable, phase_end, price_at, quantity_rule, sell_quantity, tracks_stable_orders
from .store import EVIDENCE, prune_commands

CANCELLED_REASON = "用户已取消计划"
_RETRY_DELAY = timedelta(seconds=2)


class AccountRefreshNeeded(Rejected):
    """
    当前账户存在可重试的读取阻断，可在固定计划原期限内触发一次完整核对。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(Problem("read_failed", reason))


class SubmissionResources(Protocol):
    """
    在同一只读或写事务内按最新核对基准推算发送准入所需账户资源；复查已预占原单时可排除本原单自身占用。
    """

    def __call__(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources: ...


class WorkbenchExecution(Planner):
    """
    同一实例处理账户内批次与原单；原单及预占先提交，最终发送许可在只读事务内复核，原生命令在事务外发送。
    """

    notify_authorized_plans: Callable[[], None] | None = None
    block_rejected_resource: Callable[[WriteTx, Plan], None] | None = None

    def __init__(
        self,
        uow: UnitOfWork,
        gate: WorkflowGate,
        ledger: Ledger,
        market: MarketData,
        terminal: TradingTerminal,
        clock: Clock,
        *,
        store: ExecutionStore | None = None,
        account_submission_check: Callable[[ReadTx, Plan], None],
        submission_resources: SubmissionResources,
        check_resources: Callable[[Plan, datetime], None] | None = None,
    ) -> None:
        super().__init__(uow, gate, ledger, market, terminal, clock, store=store)
        self.account_submission_check = account_submission_check
        self.submission_resources = submission_resources
        self.check_resources = check_resources
        self._retry_lock = Lock()
        self._retry_resources_at: dict[str, datetime] = {}
        self._confirmations: dict[str, Future[Order]] = {}
        self._action_lock = Lock()
        self._order_actions: dict[str, datetime | None] = {}
        self._actions_in_flight: set[str] = set()

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]:
        """
        固定完整批次后唤醒原单工作线程。入口轮次无需等待自动计划发送或受理。
        每轮由调度生成新批次身份且只规划一次，不支持同一批次重放。
        """
        with self._planning:
            plans = self._plan(batch)
        if self.notify_authorized_plans is not None and any(p.status == "authorized" for p in plans):
            self.notify_authorized_plans()
        return plans

    def expire_due_plans(self, now: datetime) -> None:
        """
        落盘所有达到截止时间的未发计划，不访问终端；没有到期项时不取得写锁。
        """
        with self.uow.read() as tx:
            due = any(plan.deadline <= now for plan in self.store.list_unsent_plans(tx))
        if due:
            with self.uow.write() as tx:
                self._expire(tx, now)
                authorized = {plan.plan_id for plan in self.store.list_plans(tx, status="authorized")}
            with self._retry_lock:
                self._retry_resources_at = {
                    pid: retry_at for pid, retry_at in self._retry_resources_at.items() if pid in authorized
                }

    def resource_retry_due(self, now: datetime) -> bool:
        """
        通知宿主唤醒固定计划的读取重试，原委托调度使用自己的节奏。
        """
        with self._retry_lock:
            return any(at <= now for at in self._retry_resources_at.values())

    def tracking_due(self, now: datetime, interval: timedelta) -> bool:
        """
        账户内至少一笔未决原单已到查询时间。首次间隔从实际发送许可起算，回报仍在途时先等关联落盘。
        """
        with self.uow.read() as tx:
            pending = self.store.list_unreconciled_orders(tx)
        with self._action_lock:
            pending_ids = {order.order_id for order in pending}
            self._order_actions = {
                oid: at
                for oid, at in self._order_actions.items()
                if oid in pending_ids or oid in self._actions_in_flight
            }
            due = [
                order
                for order in pending
                if order.order_id not in self._actions_in_flight
                and ((sent_at := self._order_actions.get(order.order_id)) is None or sent_at + interval <= now)
            ]
        if not due:
            return False
        return any(
            order.acceptance == "unknown"
            or order.reconciliation == "needs_evidence"
            or order.cancel_state in ("requested", "unknown")
            for order in due
        ) or (tracks_stable_orders(now) and self.market.trading_day(now.astimezone(BEIJING).date()) == "open")

    def _start_order_action(self, order_id: str) -> None:
        with self._action_lock:
            self._order_actions[order_id] = None
            self._actions_in_flight.add(order_id)

    def mark_dispatched(self, order_id: str) -> None:
        """
        在原生发送前记录首次查询的起点；此时原单及预占已经提交，进程退出后只核对原单。
        """
        with self._action_lock:
            self._order_actions[order_id] = self.clock.now()

    def _finish_order_action(self, order_id: str) -> None:
        with self._action_lock:
            self._actions_in_flight.discard(order_id)
            if self._order_actions.get(order_id) is None:
                self._order_actions[order_id] = self.clock.now()

    def activity_covers(self, order_id: str, started: datetime) -> bool:
        """
        上一动作若发生在本轮活动读取开始后，本轮证据不能确认该动作。
        """
        with self._action_lock:
            at = self._order_actions.get(order_id, started)
            return order_id not in self._actions_in_flight and at is not None and at <= started

    def get_batch_in_tx(self, tx: ReadTx, batch_id: str) -> Batch:
        """
        在调用方只读事务快照内按身份读取交易批次。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 交易批次稳定身份。
        :return: 匹配的交易批次。
        """
        return self.store.get_batch(tx, batch_id)

    def batches_in_tx(self, tx: ReadTx, *, run_id: str | None = None) -> tuple[Batch, ...]:
        """
        在调用方只读事务快照内列出交易批次，支持按轮次筛选。

        :param tx: 调用方活动只读或写事务句柄。
        :param run_id: 可选工作流轮次身份。
        :return: 符合条件的交易批次元组。
        """
        return self.store.list_batches(tx, run_id=run_id)

    def batch_skips_in_tx(self, tx: ReadTx, batch_id: str) -> tuple[PlanningSkip, ...]:
        """
        在调用方只读事务快照内查询指定批次未生成计划的跳过意图及阻挡身份。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 交易批次稳定身份。
        :return: 跳过意图元组。
        """
        self.store.get_batch(tx, batch_id)
        return self.store.list_batch_skips(tx, batch_id, exclude_reason=PLANNED_REASON)

    def get_plan_in_tx(self, tx: ReadTx, plan_id: str) -> Plan:
        """
        在调用方只读事务快照内按身份读取固定计划，不触发到期写事务。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 固定计划身份。
        :return: 匹配的固定计划。
        """
        return self.store.get_plan(tx, plan_id)

    def plans_in_tx(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        unit_id: str | None = None,
        status: PlanStatus | None = None,
        expired: bool = False,
    ) -> tuple[Plan, ...]:
        """
        在调用方只读事务快照内查询固定计划；失效或超期筛选按截止时间倒序返回。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 可选交易批次身份筛选。
        :param unit_id: 可选交易单元身份筛选。
        :param status: 可选计划状态筛选。
        :param expired: 是否仅筛选超期失效计划；为 True 时忽略 status 参数。
        :return: 符合条件的固定计划元组。
        """
        effective_status: PlanStatus | None = "invalid" if expired else status
        reason = EXPIRED_REASON if expired else None
        plans = self.store.list_plans(tx, batch_id=batch_id, unit_id=unit_id, status=effective_status, reason=reason)
        if effective_status == "invalid":
            newest_first = reversed(plans)
            return tuple(sorted(newest_first, key=lambda p: p.deadline, reverse=True))
        return plans

    def get_order_in_tx(self, tx: ReadTx, order_id: str) -> Order:
        """
        在调用方只读事务快照内按身份读取原单。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 原单稳定身份。
        :return: 匹配的原单。
        """
        return self.store.get_order(tx, order_id)

    def find_order_by_plan_in_tx(self, tx: ReadTx, plan_id: str) -> Order | None:
        """
        在调用方只读事务快照内按计划身份查找唯一原单。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 固定计划身份。
        :return: 关联原单，尚未建单时返回 None。
        """
        return self.store.find_order_by_plan(tx, plan_id)

    def orders_in_tx(
        self,
        tx: ReadTx,
        *,
        plan_id: str | None = None,
        unit_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
    ) -> tuple[Order, ...]:
        """
        在调用方只读事务快照内查询原单，支持按计划、单元、核对状态及发送认知过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 可选固定计划身份筛选。
        :param unit_id: 可选交易单元身份筛选。
        :param reconciliation: 可选核对状态筛选。
        :param send_state: 可选发送认知状态筛选。
        :return: 符合条件的原单元组。
        """
        return self.store.list_orders(
            tx,
            plan_id=plan_id,
            unit_id=unit_id,
            reconciliation=reconciliation,
            send_state=send_state,
        )

    def order_summary_in_tx(self, tx: ReadTx) -> OrderSummary:
        """
        在调用方只读事务快照内统计各核对状态与发送结果未知的原单计数摘要。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 原单汇总摘要。
        """
        return self.store.order_summary(tx, refreshed_at=self.clock.now())

    def order_origin_in_tx(self, tx: ReadTx, order_id: str) -> tuple[Plan, date]:
        """
        在调用方只读事务快照内读取指定原单对应的固定计划及原委托交易日。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 原单稳定身份。
        :return: (固定计划, 原委托北京交易日)。
        """
        record = self.store.get_order_origin(tx, order_id)
        return record.plan, record.trading_date

    def order_origins_in_tx(self, tx: ReadTx) -> tuple[OrderOrigin, ...]:
        """
        在调用方只读事务快照内按插入顺序列出全部原单及其来源与计划信息。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 原单来源组合记录元组。
        """
        return self.store.list_order_origins(tx)

    def get_plan(self, plan_id: str) -> Plan:
        """
        取固定计划；已过期限的未发计划显示为失效。
        """
        with self.uow.read() as tx:
            p = self.store.get_plan(tx, plan_id)
        if p.status in ("pending", "authorized") and p.deadline <= self.clock.now():
            with self.uow.write() as tx:
                self._expire(tx, self.clock.now())
                return self.store.get_plan(tx, plan_id)
        return p

    def cancel_plan(self, plan_id: str) -> Plan:
        """
        取消指定未发计划。已取消的计划按原身份返回相同结果；若发送已取得原单，拒绝时返回原单进度。
        """
        with self.uow.write() as tx:
            plan = self.store.get_plan(tx, plan_id)
            order = self.store.find_order_by_plan(tx, plan_id)
            if order is not None:
                raise Rejected(PlanCancellationConflict("blocked", "已生成原单，请继续核对或申请撤单", order=order))
            if plan.status in ("pending", "authorized"):
                reason = EXPIRED_REASON if self.clock.now() >= plan.deadline else CANCELLED_REASON
                plan = replace(plan, status="invalid", reason=reason)
                self.store.save_plan(tx, plan)
            if plan.status == "invalid" and plan.reason == CANCELLED_REASON:
                return plan
        # 即使取消被拒绝，也先提交刚刚确认的到期事实。
        raise Rejected(PlanCancellationConflict("expired", plan.reason or "固定计划已失效"))

    def get_order(self, order_id: str) -> Order:
        """
        读取原单所有独立进度。
        """
        with self.uow.read() as tx:
            return self.store.get_order(tx, order_id)

    def origin(self, order_id: str) -> tuple[Plan, date]:
        """
        为终端精确核对返回原计划和交易日，不依赖适配器进程内映射。
        """
        with self.uow.read() as tx:
            record = self.store.get_order_origin(tx, order_id)
            return record.plan, record.trading_date

    def _require(
        self,
        tx: ReadTx,
        p: Plan,
        account: AccountResources,
        data: tuple[Quote, SecurityFacts],
        now: datetime,
    ) -> None:
        if p.status not in ("pending", "authorized"):
            raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
        if now >= p.deadline:
            raise Rejected(Problem("expired", EXPIRED_REASON))
        batch = self.store.get_batch(tx, p.batch_id)
        self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now)
        self.account_submission_check(tx, p)
        phase_end(now, p.rule)
        sec = p.position.security
        price, _ = price_at(sec, p.rule, *data, now)
        if price != p.limit_price:
            raise Rejected(Problem("blocked", "定价依据已变更，不能修改原计划限价"))
        # 现金、名额、归属、T+1、冻结及差异由同事务 Ledger.reserve 核验。
        # 只有零股申报例外依赖账户全部余额，是执行规则而非账本规则。
        self._require_quantity(p, account)

    @staticmethod
    def _require_quantity(p: Plan, account: AccountResources) -> None:
        sec = p.position.security
        if p.side == "buy":
            minimum, step, maximum = quantity_rule(sec)
            if not minimum <= p.shares <= maximum or p.shares % step:
                raise Rejected(Problem("blocked", "原计划买量不符合单笔申报规则"))
        else:
            balance = next((h.shares for h in account.holdings if h.security == sec), 0)
            if balance is None:
                raise Rejected(Problem("read_failed", "卖出等待有效证券证据"))
            if not sell_quantity(p.shares, balance, sec):
                raise Rejected(Problem("blocked", "原计划卖量不再符合单笔申报规则"))

    def confirm_plan(self, plan_id: str) -> Order:
        """
        只确认固定计划，重复确认返回原单。提交异常重新读稳定身份，不在异常路径调用 send。
        """
        if self.check_resources is None:
            return self._confirm_plan(plan_id)
        with self._retry_lock:
            pending = self._confirmations.get(plan_id)
            leader = pending is None
            if pending is None:
                pending = self._confirmations[plan_id] = Future()
        if not leader:
            with self.uow.read() as tx:
                existing = self.store.find_order_by_plan(tx, plan_id)
                if existing is not None:
                    return existing
                deadline = self.store.get_plan(tx, plan_id).deadline
            try:
                return pending.result(timeout=max(0, (deadline - self.clock.now()).total_seconds()))
            except TimeoutError as exc:
                raise Rejected(Problem("timeout", "固定计划期限内未等到确认结果")) from exc
        try:
            result = self._confirm_plan(plan_id)
            pending.set_result(result)
            return result
        except Exception as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._retry_lock:
                del self._confirmations[plan_id]

    def _confirm_plan(self, plan_id: str) -> Order:
        with self.uow.read() as tx:
            existing = self.store.find_order_by_plan(tx, plan_id)
            if existing is not None:
                return existing
            p = self.store.get_plan(tx, plan_id)
        waiting_for_account = False
        try:
            if p.status not in ("pending", "authorized"):
                raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
            if self.clock.now() >= p.deadline:
                raise Rejected(Problem("expired", EXPIRED_REASON))
            if p.status == "authorized":
                with self.uow.read() as tx:
                    batch = self.store.get_batch(tx, p.batch_id)
                    self.gate.require_submission(tx, batch.workflow_id, batch.run_id, self.clock.now())
            waiting_for_account = True
            try:
                with self.uow.read() as tx:
                    self.account_submission_check(tx, p)
            except AccountRefreshNeeded:
                if self.check_resources is None:
                    raise
            with self._retry_lock:
                retry_at = self._retry_resources_at.get(plan_id)
            if retry_at is not None and self.clock.now() < retry_at:
                raise Rejected(Problem("read_failed", "等待按需账户证据重试"))
            waiting_for_account = False
            data = self._market_inputs(p.position.security, p.deadline)
            waiting_for_account = True
            try:
                order, p, staged = self._stage(plan_id, data)
            except Rejected as exc:
                if self.check_resources is None or (
                    exc.problem.code != "insufficient_assets" and not isinstance(exc, AccountRefreshNeeded)
                ):
                    raise
                try:
                    self.check_resources(p, p.deadline)
                except Rejected as read_error:
                    if read_error.problem.code in ("read_failed", "timeout", "busy"):
                        with self._retry_lock:
                            self._retry_resources_at[plan_id] = min(p.deadline, self.clock.now() + _RETRY_DELAY)
                    raise
                if self.clock.now() >= p.deadline:
                    raise Rejected(Problem("expired", EXPIRED_REASON)) from exc
                waiting_for_account = False
                data = self._market_inputs(p.position.security, p.deadline)
                waiting_for_account = True
                order, p, staged = self._stage(plan_id, data)
            if not staged:
                return order
        except (Rejected, TimeoutError, OSError) as exc:
            error = exc if isinstance(exc, Rejected) else Rejected(Problem("read_failed", "发送前读取外部事实失败"))
            if error.problem.code != "commit_unknown":
                with self.uow.write() as tx:
                    existing = self.store.find_order_by_plan(tx, plan_id)
                    if existing is not None:
                        return existing
                    old = self.store.get_plan(tx, plan_id)
                    if old.status in ("pending", "authorized"):
                        now = self.clock.now()
                        if now >= old.deadline:
                            error = Rejected(Problem("expired", EXPIRED_REASON))
                        retry = waiting_for_account and error.problem.code in ("read_failed", "timeout", "busy")
                        if retry:
                            batch = self.store.get_batch(tx, old.batch_id)
                            try:
                                self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now)
                            except Rejected:
                                retry = False
                        if retry:
                            status: PlanStatus = "authorized"
                            reason = "等待有效账户证据"
                        else:
                            status = "invalid"
                            reason = error.problem.message
                            with self._retry_lock:
                                self._retry_resources_at.pop(plan_id, None)
                        self.store.save_plan(tx, replace(old, status=status, reason=reason))
            if error is exc:
                raise
            raise error from exc
        with self._retry_lock:
            self._retry_resources_at.pop(plan_id, None)
        try:
            try:
                evidence = self.terminal.send(order.order_id, p, p.deadline)
            # 第三方发送可能抛任意异常，原单已持久化，只查不重发。
            except Exception:  # noqa: BLE001
                return self.get_order(order.order_id)
            return self.reconcile_order(order.order_id, evidence)
        finally:
            self._finish_order_action(order.order_id)

    def _stage(self, plan_id: str, data: tuple[Quote, SecurityFacts]) -> tuple[Order, Plan, bool]:
        staged = False
        try:
            with self.uow.write() as tx:
                p = self.store.get_plan(tx, plan_id)
                existing = self.store.find_order_by_plan(tx, plan_id)
                if existing is not None:
                    return existing, p, False
                now = self.clock.now()
                account = self.submission_resources(tx)
                self._require(tx, p, account, data, now)
                if p.side == "buy" and account.available_cash is None:
                    raise Rejected(Problem("read_failed", "买入等待有效现金证据"))
                order = Order(
                    uuid4().hex,
                    p.plan_id,
                    None,
                    "possibly_sent",
                    "unknown",
                    "unknown",
                    "none",
                    0,
                    Decimal(0),
                    Decimal(0),
                    "needs_evidence",
                )
                self.ledger.reserve(tx, order.order_id, p, account)
                self.store.save_order(tx, order)
                self.store.insert_origin(tx, order.order_id, now.astimezone(BEIJING).date())
                self.store.save_plan(tx, replace(p, status="submitted", reason=None))
                self._start_order_action(order.order_id)
                staged = True
            return order, p, True
        except Exception as exc:
            if staged:
                self._finish_order_action(order.order_id)
            if not staged and not isinstance(exc, DatabaseError):
                raise
            with self.uow.read() as tx:
                existing = self.store.find_order_by_plan(tx, plan_id)
                if existing is not None:
                    return existing, self.store.get_plan(tx, plan_id), False
            raise Rejected(Problem("commit_unknown", "发送前事务未确认，没有调用终端")) from exc

    def permit_send(self, order_id: str, plan: Plan) -> None:
        """
        在只读事务内复查已预占的固定计划、提交授权、账户阻断及预占资源，退出事务后再由终端提交原生命令。
        原单先前已提交，跨发送点后只能核对，不持数据库锁等待外部窗口响应。
        """
        try:
            with self.uow.read() as tx:
                now = self.clock.now()
                current = self.store.get_plan(tx, plan.plan_id)
                order = self.store.get_order(tx, order_id)
                if current.status != "submitted" or order.reconciliation == "reconciled" or now >= plan.deadline:
                    raise BeforeSendError("固定计划或原单已失效，未发送")
                batch = self.store.get_batch(tx, plan.batch_id)
                self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now)
                self.account_submission_check(tx, plan)
                phase_end(now, plan.rule)
                account = self.submission_resources(tx, exclude_order_id=order_id)
                account = self.ledger.check_reserved_submission(tx, order_id, plan, account)
                self._require_quantity(plan, account)
        except (Rejected, DatabaseError) as exc:
            raise BeforeSendError("发送许可已失效，未发送") from exc

    def observe_terminal(self, order_id: str, evidence: OrderEvidence) -> tuple[Order, bool]:
        """
        保存自动采集的终端观察。已核清原单出现矛盾证据时不入账、不保存，原单保持已核清；
        真实资产偏差由账户核对按证券和现金阻断。

        :return: 当前原单，以及本次观察是否与已核清事实矛盾。
        """
        order, conflict, _ = self.observe_collection(order_id, evidence, None)
        return order, conflict

    def observe_collection(
        self,
        order_id: str,
        evidence: OrderEvidence,
        expected_revision: int | None,
        *,
        activity_started: datetime | None = None,
    ) -> tuple[Order, bool, int]:
        """
        保存采集结果并返回本次本地变动后的资源版本；联合核对可用预期版本排除并发变动。
        """
        with self.uow.write() as tx:
            if expected_revision is not None and resource_revision(tx) != expected_revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
            order = self.store.get_order(tx, order_id)
            if activity_started is not None and not self.activity_covers(order_id, activity_started):
                return order, False, resource_revision(tx)
            try:
                with tx.savepoint("terminal_observation"):
                    observed = apply_evidence(
                        tx, self.ledger, order_id, evidence, self.clock.now(), None, refresh_observation=True
                    )
                    self._request_rejection_check(tx, observed, evidence)
                    return observed, False, resource_revision(tx)
            except Rejected as exc:
                if exc.problem.code != "invalid" or order.reconciliation != "reconciled":
                    raise
                return order, True, resource_revision(tx)

    def reconcile_order(self, order_id: str, evidence: OrderEvidence, key: str | None = None) -> Order:
        """
        将结构化原单证据、成交、预占和账本变化作为单个事务提交。
        """
        try:
            with self.uow.write() as tx:
                result = apply_evidence(tx, self.ledger, order_id, evidence, self.clock.now(), key)
                request = self._request_rejection_check(tx, result, evidence) if key is None else None
        except DatabaseError as exc:
            with self.uow.read() as tx:
                if EVIDENCE.find(tx, evidence.evidence_id) == evidence:
                    return self.store.get_order(tx, order_id)
            raise Rejected(Problem("commit_unknown", "原单证据提交未确认，未盲目重复记账")) from exc
        if request is not None:
            self._check_rejection(order_id, request)
        return result

    def _request_rejection_check(self, tx: WriteTx, result: Order, evidence: OrderEvidence) -> Plan | None:
        if self.check_resources is None or not evidence.resource_rejected or result.termination != "rejected":
            return None
        plan = self.store.get_plan(tx, result.plan_id)
        inserted = (
            legacy_write_conn(tx)
            .execute("INSERT OR IGNORE INTO ex_resource_rejection VALUES (?, 'pending')", (result.order_id,))
            .rowcount
        )
        if not inserted:
            return None
        if self.block_rejected_resource is not None:
            self.block_rejected_resource(tx, plan)
        return plan

    def _check_rejection(self, order_id: str, plan: Plan) -> None:
        if self.check_resources is None:
            return
        with self.uow.write() as tx:
            if not (
                legacy_write_conn(tx)
                .execute(
                    "UPDATE ex_resource_rejection SET state='checking' WHERE order_id=? AND state='pending'",
                    (order_id,),
                )
                .rowcount
            ):
                return
        try:
            self.check_resources(plan, self.clock.now() + timedelta(seconds=5))
        except Rejected as exc:
            state = "pending" if exc.problem.code in ("read_failed", "timeout", "busy") else "checked"
        else:
            state = "checked"
        with self.uow.write() as tx:
            legacy_write_conn(tx).execute(
                "UPDATE ex_resource_rejection SET state=? WHERE order_id=?", (state, order_id)
            )

    def query_order(self, order_id: str, key: str | None = None, *, deadline: datetime | None = None) -> Order:
        """
        按原单身份查询，期限独立于已失效的计划。手动查询失败仅提示，不新增券商证据；后台补查保留原语义。
        """
        order = self.get_order(order_id)
        end = deadline or self.clock.now() + timedelta(seconds=5)
        if key is not None:
            with self.uow.write() as tx:
                if not (
                    legacy_write_conn(tx)
                    .execute("INSERT OR IGNORE INTO ex_command VALUES ('query',?,?, '')", (order_id, key))
                    .rowcount
                ):
                    return self.store.get_order(tx, order_id)
            try:
                try:
                    evidence = self.terminal.query(order, end)
                except Rejected:
                    raise
                except Exception as exc:
                    raise Rejected(Problem("read_failed", "本次未能核实原单委托与成交")) from exc
                result, conflict = self.observe_terminal(order_id, evidence)
                if conflict:
                    raise Rejected(Problem("insufficient_evidence", "新证据与已核对结果冲突，请人工核对"))
                return result
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise
                # 已知未保存新证据，允许网络重试沿用同一查询键再次读取。
                with self.uow.write() as tx:
                    legacy_write_conn(tx).execute(
                        "DELETE FROM ex_command WHERE action='query' AND target=? AND key=?", (order_id, key)
                    )
                raise Rejected(replace(exc.problem, message=f"{exc.problem.message}；本次未更新原单")) from exc
        try:
            evidence = self.terminal.query(order, end)
        # 查询驱动异常不能作为拒单或撤余证据，保留有来源和日期的未知观察。
        except Exception:  # noqa: BLE001
            _, day = self.origin(order_id)
            evidence = OrderEvidence(
                uuid4().hex,
                order_id,
                order.external_order_id,
                self.clock.now(),
                day,
                "原单查询未能取得终端证据",
                "unknown",
                None,
                None,
                (),
            )
        return self.observe_terminal(order_id, evidence)[0]

    def cancel_order(self, order_id: str, key: str) -> Order:
        """
        仅申请撤单；先记请求，再调用终端。撤单结果未知不重发、不释放。
        """
        now = self.clock.now()
        _, day = self.origin(order_id)
        open_day = self.market.trading_day(now.astimezone(BEIJING).date()) == "open"
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            order = self.store.get_order(tx, order_id)
            if conn.execute(
                "SELECT 1 FROM ex_command WHERE action='cancel' AND target=? AND key=?", (order_id, key)
            ).fetchone():
                return order
            if (
                order.reconciliation == "reconciled"
                or not order.external_order_id
                or not open_day
                or day != now.astimezone(BEIJING).date()
                or not cancellable(self.clock.now())
            ):
                raise Rejected(Problem("blocked", "当前时段、原单状态或身份不支持撤单"))
            if order.cancel_state in ("unknown", "requested", "confirmed"):
                return order
            conn.execute("INSERT INTO ex_command VALUES ('cancel',?,?, '')", (order_id, key))
            order = replace(order, cancel_state="requested")
            self.store.save_order(tx, order)
            self._start_order_action(order_id)
        try:
            try:
                evidence = self.terminal.cancel(order, now + timedelta(seconds=5))
            # 明确拒绝的是本次撤单，不是原单。其他驱动错误不能证明撤单结果。
            except Exception as exc:  # noqa: BLE001
                denied = isinstance(exc, Rejected) and exc.problem.code in ("unsupported", "blocked")
                with self.uow.write() as tx:
                    order = self.store.get_order(tx, order_id)
                    if order.cancel_state == "requested":
                        order = replace(order, cancel_state="rejected" if denied else "unknown")
                        self.store.save_order(tx, order)
                    return order
            return self.reconcile_order(order_id, evidence)
        finally:
            self._finish_order_action(order_id)

    def retry_authorized_plans(self) -> None:
        """
        处理终端明确拒单的资源核对，并在原期限内重试尚未发送的已确认计划。
        """
        with self.uow.write() as tx:
            self._expire(tx, self.clock.now())
            waiting = self.store.list_plans(tx, status="authorized")
            rejections = tuple(
                (oid, self.store.get_plan(tx, self.store.get_order(tx, oid).plan_id))
                for (oid,) in legacy_write_conn(tx).execute(
                    "SELECT order_id FROM ex_resource_rejection WHERE state='pending'"
                )
            )
        for order_id, plan in rejections:
            self._check_rejection(order_id, plan)
        for plan in waiting:
            try:
                self.confirm_plan(plan.plan_id)
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise

    def has_pending_work(self) -> bool:
        """
        返回是否有待提交的授权计划或待补查的资源拒单，供宿主决定是否运行后台任务。
        """
        with self.uow.read() as tx:
            return bool(
                self.store.list_plans(tx, status="authorized")
                or legacy_read_conn(tx)
                .execute("SELECT 1 FROM ex_resource_rejection WHERE state='pending' LIMIT 1")
                .fetchone()
            )

    def recover(self) -> None:
        """
        重启失效所有未发计划，保留既有原单和占用，供启动账户核对恢复证据。
        """
        with self.uow.write() as tx:
            prune_commands(tx, self.clock.now().astimezone(BEIJING).date())
            legacy_write_conn(tx).execute("UPDATE ex_resource_rejection SET state='pending' WHERE state='checking'")
            for p in self.store.list_unsent_plans(tx):
                self.store.save_plan(tx, replace(p, status="invalid", reason="重启后原计划失效"))
