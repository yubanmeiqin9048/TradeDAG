"""
单账户执行服务。提交前写入稳定原单；只有确认提交成功的调用者可以跨终端发送点。
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from sqlite3 import DatabaseError
from threading import Lock
from typing import Literal, Protocol
from uuid import uuid4

from contracts.boundaries import capture_untrusted
from contracts.common import BEIJING, Clock, Problem, Rejected, Security, Side
from contracts.data import MarketData, MarketDemand, MarketUpdate, Quote, SecurityFacts
from contracts.dry_run import DryRunPreviewSkip
from contracts.execution import (
    Batch,
    BookedFill,
    ExecutionFunnelRaw,
    FillRecord,
    Intent,
    OpenOrderSnapshot,
    Order,
    OrderActions,
    OrderEvidence,
    OrderLifecycleNotification,
    OrderSummary,
    OrderTerminalNotification,
    Plan,
    PlanCancellationConflict,
    PlanningSkip,
    RunTradeEvidence,
    SimulatedMatch,
    TradingTerminal,
)
from contracts.ledger import AccountRefreshNeeded, AccountResources, Ledger, TradingEnvironment
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workflows import OrderEventFacts, OrderEventKind, OrderEventScope, WorkflowGate
from diagnostics import logger
from storage.account_state import resource_revision
from storage.execution import (
    ExecutionStore,
    OrderOrigin,
    PendingResourceRejection,
    PlanStatus,
    ReconciliationStatus,
    SendState,
    SimulatedBaseline,
)

from .evidence import apply_evidence
from .matching import (
    consume_market_update,
    matching_demands,
    recover_simulated_orders,
)
from .planning import EXPIRED_REASON, PLANNED_REASON, Planner, _valuation_price
from .rules import (
    cancel_rejection_reason,
    cancellable,
    initial_waiting_reason,
    phase_end,
    quantity_rule,
    sell_quantity,
    tracks_stable_orders,
    verify_plan_submission_price,
)

CANCELLED_REASON = "用户已取消计划"
_RETRY_DELAY = timedelta(seconds=2)


class SubmissionResources(Protocol):
    """
    在同一只读或写事务内按最新核对基准推算发送准入所需账户资源；复查已预占原单时可排除本原单自身占用。
    """

    def __call__(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources: ...


@dataclass(frozen=True)
class ResourceRejectionDemand:
    """
    终端因资金或持仓不足明确拒单后，需要外层阻断并触发对应资源核对的需求。
    """

    order_id: str
    plan: Plan


@dataclass(frozen=True)
class ResourceCheckDemand:
    """
    固定计划发送前遇到资源不足或可重试读取阻断时，向最外层返回的按需完整核对需求。
    """

    plan: Plan
    reason: Rejected


@dataclass(frozen=True)
class StagedOrder:
    """
    固定计划准备发送阶段的结果；staged 为 True 时外层须在事务外调用终端并在结束时调用 finish_order_action。
    """

    order: Order
    plan: Plan
    staged: bool


@dataclass(frozen=True)
class CollectionObservation:
    """
    采集阶段应用单笔原单证据后的结构化结果；不持锁回调账户阻断或完整核对。
    """

    order: Order
    conflict: bool
    resource_revision: int
    rejection_demand: ResourceRejectionDemand | None = None


class WorkbenchExecution(Planner):
    """
    同一实例处理账户内批次与原单；原单及预占先提交，最终发送许可在只读事务内复核，原生命令在事务外发送。
    """

    notify_authorized_plans: Callable[[], None] | None = None
    cancel_reconciler: Callable[[str, OrderEvidence], Order] | None = None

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
    ) -> None:
        super().__init__(uow, gate, ledger, market, terminal, clock, store=store)
        self.account_submission_check = account_submission_check
        self.submission_resources = submission_resources
        self._retry_lock = Lock()
        self._retry_resources_at: dict[str, datetime] = {}
        self._action_lock = Lock()
        self._order_actions: dict[str, datetime | None] = {}
        self._actions_in_flight: set[str] = set()
        self._order_event_tx_listeners: list[Callable[[WriteTx, tuple[OrderLifecycleNotification, ...]], None]] = []
        self._order_event_commit_listeners: list[Callable[[], None]] = []

    def add_order_event_listener(
        self,
        tx_listener: Callable[[WriteTx, tuple[OrderLifecycleNotification, ...]], None],
        on_commit: Callable[[], None] | None = None,
    ) -> None:
        """
        注册原单成交与终结生命周期监听：tx_listener 在同一写事务内原子入队，on_commit 在事务提交后唤醒派发。
        """
        self._order_event_tx_listeners.append(tx_listener)
        if on_commit is not None:
            self._order_event_commit_listeners.append(on_commit)

    def _notify_order_events_in_tx(self, tx: WriteTx, notifications: Sequence[OrderLifecycleNotification]) -> None:
        if not notifications or not self._order_event_tx_listeners:
            return
        payload = tuple(notifications)
        for listener in self._order_event_tx_listeners:
            listener(tx, payload)

    def notify_order_events_committed(self) -> None:
        """
        在原单证据或模拟撮合写事务提交后通知已注册监听器立即派发排队事件。
        """
        for listener in self._order_event_commit_listeners:
            listener()

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]:
        """
        固定完整批次后唤醒原单工作线程。入口轮次无需等待自动计划发送或受理。
        每轮由调度生成新批次身份且只规划一次，不支持同一批次重放。
        """
        with self._account_plan_lock:
            plans = self._plan(batch)
        logger.info(
            "batch.planned",
            workflow_id=batch.workflow_id,
            run_id=batch.run_id,
            batch_id=batch.batch_id,
            input_total=len(batch.intents),
            output_total=len(plans),
        )
        if self.notify_authorized_plans is not None and any(p.status == "authorized" for p in plans):
            self.notify_authorized_plans()
        return plans

    def preview_batch(self, batch: Batch) -> tuple[tuple[Plan, ...], tuple[DryRunPreviewSkip, ...]]:
        """
        以只读模式执行同轮交易规划，返回预览计划与跳过原因；不写入批次、计划、决策或触发任何终端操作。
        """
        return self._preview_plan(batch)

    def recent_order_event_facts_in_tx(
        self,
        tx: ReadTx,
        *,
        workflow_id: str,
        event_kind: OrderEventKind,
        scope: OrderEventScope,
        node_ids: tuple[str, ...] = (),
        unit_ids: tuple[str, ...] = (),
        side: Side | None = None,
        limit: int = 50,
    ) -> tuple[tuple[str, OrderEventFacts], ...]:
        """
        从持久化原单与成交记录中只读合成近期匹配的真实委托事件样本，供试运行在尚未产生队列记录时亦可选用真实记录。
        """
        node_set = frozenset(node_ids)
        unit_set = frozenset(unit_ids)
        batch_wf_cache: dict[str, str] = {}
        orders = self.store.list_orders(tx)
        found: list[tuple[str, OrderEventFacts]] = []

        for order in reversed(orders):
            plan = self.store.find_plan(tx, order.plan_id)
            if plan is None:
                continue
            src_wf = batch_wf_cache.get(plan.batch_id)
            if src_wf is None:
                src_wf = self.store.get_batch(tx, plan.batch_id).workflow_id
                batch_wf_cache[plan.batch_id] = src_wf
            if scope == "current_workflow" and src_wf != workflow_id:
                continue
            plan_nodes = plan.source_node_ids or (plan.main_node_id,)
            if node_set and not (set(plan_nodes) & node_set):
                continue
            if unit_set and plan.position.unit_id not in unit_set:
                continue
            if side is not None and plan.side != side:
                continue

            fill_rows = tuple(reversed(self.store.list_fill_records(tx, order_id=order.order_id)))
            if event_kind in ("each_fill", "first_fill"):
                if not fill_rows:
                    continue
                cum_shares = 0
                cum_amount = Decimal(0)
                for idx, row in enumerate(fill_rows):
                    fill = row.fill
                    cum_shares += fill.shares
                    cum_amount += fill.amount
                    if event_kind == "first_fill" and idx > 0:
                        break
                    fill_price = (fill.amount / Decimal(fill.shares)) if fill.shares > 0 else None
                    avg_price = (cum_amount / Decimal(cum_shares)) if cum_shares > 0 else None
                    fill_time = row.filled_at or order.effective_at or plan.generated_at
                    facts = OrderEventFacts(
                        event_kind=event_kind,
                        order_id=order.order_id,
                        plan_id=plan.plan_id,
                        source_workflow_id=src_wf,
                        source_node_id=plan.main_node_id,
                        source_node_ids=plan_nodes,
                        unit_id=plan.position.unit_id,
                        environment=order.environment,
                        side=plan.side,
                        security=plan.position.security,
                        event_time=fill_time,
                        fill_id=fill.fill_id,
                        fill_price=fill_price,
                        fill_shares=fill.shares,
                        fill_amount=fill.amount,
                        cumulative_filled_shares=cum_shares,
                        cumulative_filled_amount=cum_amount,
                        average_fill_price=avg_price,
                    )
                    found.append((f"ord:{order.order_id}:{event_kind}:{fill.fill_id}", facts))
            else:
                term = order.termination
                matched = (
                    (event_kind == "all_filled" and term == "filled")
                    or (event_kind == "cancelled_remainder" and term == "remainder_cancelled")
                    or (event_kind == "rejected_or_unsent" and term in ("rejected", "not_sent"))
                    or (
                        event_kind == "any_terminal"
                        and term in ("filled", "remainder_cancelled", "rejected", "not_sent")
                    )
                )
                if not matched:
                    continue
                evidences = self.store.list_evidence(tx, order_id=order.order_id)
                last_fill_time = fill_rows[-1].filled_at if fill_rows else None
                event_time = (
                    last_fill_time
                    or (evidences[-1].observed_at if evidences else None)
                    or order.effective_at
                    or plan.generated_at
                )
                avg_price = (order.filled_amount / Decimal(order.filled_shares)) if order.filled_shares > 0 else None
                facts = OrderEventFacts(
                    event_kind=event_kind,
                    order_id=order.order_id,
                    plan_id=plan.plan_id,
                    source_workflow_id=src_wf,
                    source_node_id=plan.main_node_id,
                    source_node_ids=plan_nodes,
                    unit_id=plan.position.unit_id,
                    environment=order.environment,
                    side=plan.side,
                    security=plan.position.security,
                    event_time=event_time,
                    termination=term,
                    cumulative_filled_shares=order.filled_shares,
                    cumulative_filled_amount=order.filled_amount,
                    average_fill_price=avg_price,
                )
                found.append((f"ord:{order.order_id}:{event_kind}", facts))

        found.sort(key=lambda item: item[1].event_time, reverse=True)
        return tuple(found[:limit])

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
            pending = self.store.list_unreconciled_orders(tx, environment="live")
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
        cycle_id: str | None = None,
        status: PlanStatus | None = None,
        expired: bool = False,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        """
        在调用方只读事务快照内查询固定计划；失效或超期筛选按截止时间倒序返回。

        :param tx: 调用方活动只读或写事务句柄。
        :param batch_id: 可选交易批次身份筛选。
        :param unit_id: 可选交易单元身份筛选。
        :param cycle_id: 可选模拟周期身份筛选。
        :param status: 可选计划状态筛选。
        :param expired: 是否仅筛选超期失效计划；为 True 时忽略 status 参数。
        :param environment: 可选交易环境筛选。
        :return: 符合条件的固定计划元组。
        """
        effective_status: PlanStatus | None = "invalid" if expired else status
        reason = EXPIRED_REASON if expired else None
        plans = self.store.list_plans(
            tx,
            batch_id=batch_id,
            unit_id=unit_id,
            cycle_id=cycle_id,
            status=effective_status,
            reason=reason,
            environment=environment,
        )
        if effective_status == "invalid":
            newest_first = reversed(plans)
            return tuple(sorted(newest_first, key=lambda p: p.deadline, reverse=True))
        return plans

    def plans_page_in_tx(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        status: PlanStatus | None = None,
        expired: bool = False,
        environment: TradingEnvironment | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Plan, ...], int]:
        """
        在调用方只读事务快照内分页查询固定计划及总数，避免全表反序列化。
        """
        effective_status: PlanStatus | None = "invalid" if expired else status
        reason = EXPIRED_REASON if expired else None
        return self.store.list_plans_page(
            tx,
            batch_id=batch_id,
            unit_id=unit_id,
            cycle_id=cycle_id,
            status=effective_status,
            reason=reason,
            environment=environment,
            offset=offset,
            limit=limit,
        )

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
        cycle_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
        environment: TradingEnvironment | None = None,
        open_only: bool = False,
    ) -> tuple[Order, ...]:
        """
        在调用方只读事务快照内查询原单，支持按计划、单元、模拟周期、核对状态、发送认知、交易环境与未完成筛选过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param plan_id: 可选固定计划身份筛选。
        :param unit_id: 可选交易单元身份筛选。
        :param cycle_id: 可选模拟周期身份筛选。
        :param reconciliation: 可选核对状态筛选。
        :param send_state: 可选发送认知状态筛选。
        :param environment: 可选交易环境筛选。
        :param open_only: 为 True 时仅返回未完成（未核清）原单。
        :return: 符合条件的原单元组。
        """
        return self.store.list_orders(
            tx,
            plan_id=plan_id,
            unit_id=unit_id,
            cycle_id=cycle_id,
            reconciliation=reconciliation,
            send_state=send_state,
            environment=environment,
            open_only=open_only,
        )

    def orders_page_in_tx(
        self,
        tx: ReadTx,
        *,
        plan_id: str | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
        reconciliation: ReconciliationStatus | None = None,
        send_state: SendState | None = None,
        environment: TradingEnvironment | None = None,
        open_only: bool = False,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[Order, ...], int]:
        """
        在调用方只读事务快照内分页查询原单及匹配总数。
        """
        return self.store.list_orders_page(
            tx,
            plan_id=plan_id,
            unit_id=unit_id,
            cycle_id=cycle_id,
            reconciliation=reconciliation,
            send_state=send_state,
            environment=environment,
            open_only=open_only,
            offset=offset,
            limit=limit,
        )

    def order_summary_in_tx(
        self,
        tx: ReadTx,
        *,
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        cycle_id: str | None = None,
    ) -> OrderSummary:
        """
        在调用方只读事务快照内统计各核对状态与发送结果未知的原单计数摘要，支持按环境、单元与周期过滤。

        :param tx: 调用方活动只读或写事务句柄。
        :param environment: 可选交易环境筛选。
        :param unit_id: 可选交易单元筛选。
        :param cycle_id: 可选模拟周期筛选。
        :return: 原单汇总摘要。
        """
        return self.store.order_summary(
            tx, refreshed_at=self.clock.now(), environment=environment, unit_id=unit_id, cycle_id=cycle_id
        )

    def order_origin_in_tx(self, tx: ReadTx, order_id: str) -> tuple[Plan, date]:
        """
        在调用方只读事务快照内读取指定原单对应的固定计划及原委托交易日。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 原单稳定身份。
        :return: (固定计划, 原委托北京交易日)。
        """
        record = self.store.get_order_origin(tx, order_id)
        return record.plan, record.trading_date

    def order_origins_in_tx(
        self, tx: ReadTx, *, environment: TradingEnvironment | None = None
    ) -> tuple[OrderOrigin, ...]:
        """
        在调用方只读事务快照内按插入顺序列出原单及其来源与计划信息，可按交易环境筛选。

        :param tx: 调用方活动只读或写事务句柄。
        :param environment: 可选交易环境筛选；为空时返回全部环境。
        :return: 原单来源组合记录元组。
        """
        return self.store.list_order_origins(tx, environment=environment)

    def list_order_fills_in_tx(self, tx: ReadTx, order_id: str) -> tuple[BookedFill, ...]:
        """
        在调用方只读事务快照内按插入顺序列出指定原单已入账的成交明细；原单不存在时抛出 not_found。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 本地原单稳定身份。
        :return: 指定原单的已入账成交元组。
        """
        self.store.get_order(tx, order_id)
        return self.store.list_fills(tx, order_id=order_id)

    def list_fill_records_in_tx(
        self,
        tx: ReadTx,
        *,
        fee_by_fill: Mapping[str, Decimal],
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        order_id: str | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecord, ...]:
        """
        在调用方只读事务快照内按入账倒序组装全局成交视图，结合账本费用增量与全链路溯源信息。

        :param tx: 调用方活动只读或写事务句柄。
        :param fee_by_fill: 账本提供的 fill_id 到费用增量（元）映射。
        :param environment: 可选交易环境筛选。
        :param unit_id: 可选交易单元筛选。
        :param order_id: 可选原单身份筛选。
        :param cycle_id: 可选模拟周期身份筛选。
        :return: 全局已入账成交视图元组（最新入账在前）。
        """
        rows = self.store.list_fill_records(
            tx, environment=environment, unit_id=unit_id, order_id=order_id, cycle_id=cycle_id
        )
        zero = Decimal(0)
        cent = Decimal("0.01")
        price_step = Decimal("0.0001")
        records: list[FillRecord] = []
        for row in rows:
            fill = row.fill
            exact = fill.amount / Decimal(fill.shares) if fill.shares > 0 else zero
            rounded_cent = exact.quantize(cent, rounding=ROUND_HALF_UP)
            price = rounded_cent if exact == rounded_cent else exact.quantize(price_step, rounding=ROUND_HALF_UP)
            records.append(
                FillRecord(
                    fill_id=fill.fill_id,
                    broker_fill_id=fill.broker_fill_id,
                    order_id=row.order.order_id,
                    plan_id=row.plan.plan_id,
                    batch_id=row.batch.batch_id,
                    workflow_id=row.batch.workflow_id,
                    run_id=row.batch.run_id,
                    main_node_id=row.plan.main_node_id,
                    cycle_id=row.plan.cycle_id,
                    environment=row.order.environment,
                    position=row.plan.position,
                    side=row.plan.side,
                    trading_date=fill.trading_date,
                    filled_at=row.filled_at,
                    shares=fill.shares,
                    price=price,
                    amount=fill.amount,
                    fee=fee_by_fill.get(fill.fill_id, zero),
                )
            )
        return tuple(records)

    def list_fill_records_page_in_tx(
        self,
        tx: ReadTx,
        *,
        fee_lookup: Callable[[Sequence[str]], Mapping[str, Decimal]],
        environment: TradingEnvironment | None = None,
        unit_id: str | None = None,
        order_id: str | None = None,
        cycle_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[tuple[FillRecord, ...], int]:
        """
        在调用方只读事务快照内按入账倒序分页组装全局成交视图，仅按当前页读取费用与撮合时间。
        """
        rows, total = self.store.list_fill_records_page(
            tx,
            environment=environment,
            unit_id=unit_id,
            order_id=order_id,
            cycle_id=cycle_id,
            offset=offset,
            limit=limit,
        )
        if not rows:
            return (), total
        fee_by_fill = fee_lookup(tuple(row.fill.fill_id for row in rows))
        zero = Decimal(0)
        cent = Decimal("0.01")
        price_step = Decimal("0.0001")
        records: list[FillRecord] = []
        for row in rows:
            fill = row.fill
            exact = fill.amount / Decimal(fill.shares) if fill.shares > 0 else zero
            rounded_cent = exact.quantize(cent, rounding=ROUND_HALF_UP)
            price = rounded_cent if exact == rounded_cent else exact.quantize(price_step, rounding=ROUND_HALF_UP)
            records.append(
                FillRecord(
                    fill_id=fill.fill_id,
                    broker_fill_id=fill.broker_fill_id,
                    order_id=row.order.order_id,
                    plan_id=row.plan.plan_id,
                    batch_id=row.batch.batch_id,
                    workflow_id=row.batch.workflow_id,
                    run_id=row.batch.run_id,
                    main_node_id=row.plan.main_node_id,
                    cycle_id=row.plan.cycle_id,
                    environment=row.order.environment,
                    position=row.plan.position,
                    side=row.plan.side,
                    trading_date=fill.trading_date,
                    filled_at=row.filled_at,
                    shares=fill.shares,
                    price=price,
                    amount=fill.amount,
                    fee=fee_by_fill.get(fill.fill_id, zero),
                )
            )
        return tuple(records), total

    def batch_workflows_in_tx(self, tx: ReadTx, batch_ids: Sequence[str] = ()) -> dict[str, str]:
        """
        在调用方只读事务快照内轻量读取批次到工作流身份映射。
        """
        return self.store.list_batch_workflows(tx, batch_ids)

    def fill_timestamps_in_tx(
        self,
        tx: ReadTx,
        *,
        sim_order_ids: Sequence[str] = (),
        live_order_ids: Sequence[str] = (),
    ) -> tuple[dict[str, datetime], dict[tuple[str, str, str], datetime]]:
        """
        在调用方只读事务快照内轻量解析成交发生时刻。
        """
        return self.store.list_fill_timestamps(tx, sim_order_ids=sim_order_ids, live_order_ids=live_order_ids)

    def execution_funnel_raw_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...],
        workflow_id: str | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
        cycle_started_by_unit: Mapping[str, datetime] | None = None,
        cutoff_date: date | None = None,
        target_date: date | None = None,
    ) -> ExecutionFunnelRaw:
        """
        在调用方只读事务快照内聚合总览执行漏斗与滑点分析所需的原始记录。
        """
        return self.store.list_execution_funnel_raw(
            tx,
            unit_ids=unit_ids,
            workflow_id=workflow_id,
            active_cycles=active_cycles,
            cycle_started_by_unit=cycle_started_by_unit,
            cutoff_date=cutoff_date,
            target_date=target_date,
            planned_reason=PLANNED_REASON,
        )

    def list_order_evidence_in_tx(self, tx: ReadTx, order_id: str) -> tuple[OrderEvidence, ...]:
        """
        在调用方只读事务快照内按插入顺序列出指定原单已记录的结构化证据；原单不存在时抛出 not_found。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 本地原单稳定身份。
        :return: 指定原单的原单证据元组。
        """
        self.store.get_order(tx, order_id)
        return self.store.list_evidence(tx, order_id=order_id)

    def list_order_matches_in_tx(self, tx: ReadTx, order_id: str) -> tuple[SimulatedMatch, ...]:
        """
        在调用方只读事务快照内按插入顺序列出指定模拟原单已记录的撮合依据；原单不存在时抛出 not_found。

        :param tx: 调用方活动只读或写事务句柄。
        :param order_id: 本地原单稳定身份。
        :return: 指定原单的模拟撮合依据元组。
        """
        self.store.get_order(tx, order_id)
        return self.store.list_sim_matches(tx, order_id=order_id)

    def market_demands(self, now: datetime) -> tuple[MarketDemand, ...]:
        """
        汇总当前待集合竞价与连续竞价撮合的开放模拟委托行情需求，供宿主统一行情调度去重采集。

        :param now: 当前调度时刻。
        :return: 待采集的行情需求元组。
        """
        with self.uow.read() as tx:
            return matching_demands(tx, self.store, self.ledger, self.market, now)

    def consume_market_update(self, tx: WriteTx, update: MarketUpdate) -> None:
        """
        在统一行情调度传入的短写事务内消费一次市场行情更新（盘口或集合竞价）并撮合所有相关模拟委托。

        :param tx: 行情调度持有的活动写事务句柄。
        :param update: 宿主判断后的市场行情更新事件。
        """
        notifications: list[OrderLifecycleNotification] = []
        consume_market_update(tx, self.store, self.ledger, self.market, update, notifications=notifications)
        self._notify_order_events_in_tx(tx, notifications)

    def settle_simulated_sessions(self, now: datetime) -> None:
        """
        推进跨交易日遗留的未终结模拟委托：仅在检测到前日开放模拟委托时取得写锁，
        记录跳过前日收盘竞价并释放冻结资金及股份，不触碰实盘原单。

        :param now: 当前调度时刻。
        """
        today = now.astimezone(BEIJING).date()
        with self.uow.read() as tx:
            stale = any(origin.trading_date < today for origin in self.store.list_open_simulated_origins(tx))
        if stale:
            notifications: list[OrderLifecycleNotification] = []
            with self.uow.write() as tx:
                recover_simulated_orders(
                    tx, self.store, self.ledger, now, on_startup=False, notifications=notifications
                )
                self._notify_order_events_in_tx(tx, notifications)
            if notifications:
                self.notify_order_events_committed()

    def pending_plans_in_tx(
        self,
        tx: ReadTx,
        *,
        limit: int | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        """
        在调用方只读事务快照内按截止时间升序列出待确认固定计划，供首屏待处理聚合使用。

        :param tx: 调用方活动只读或写事务句柄。
        :param limit: 可选最大返回条数。
        :param environment: 可选交易环境筛选。
        :return: 待确认固定计划元组。
        """
        plans = tuple(
            sorted(self.store.list_plans(tx, status="pending", environment=environment), key=lambda plan: plan.deadline)
        )
        return plans if limit is None else plans[:limit]

    def authorized_plans_in_tx(
        self,
        tx: ReadTx,
        *,
        limit: int | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        """
        在调用方只读事务快照内按截止时间升序列出已授权待发送计划，供首屏待处理聚合使用。

        :param tx: 调用方活动只读或写事务句柄。
        :param limit: 可选最大返回条数。
        :param environment: 可选交易环境筛选。
        :return: 已授权待发送固定计划元组。
        """
        plans = tuple(
            sorted(
                self.store.list_plans(tx, status="authorized", environment=environment), key=lambda plan: plan.deadline
            )
        )
        return plans if limit is None else plans[:limit]

    def recent_invalid_plans_in_tx(
        self,
        tx: ReadTx,
        *,
        limit: int | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]:
        """
        在调用方只读事务快照内按最新写入与截止时间倒序列出最近失效计划，供首屏待处理聚合使用。

        :param tx: 调用方活动只读或写事务句柄。
        :param limit: 可选最大返回条数。
        :param environment: 可选交易环境筛选。
        :return: 最近失效固定计划元组。
        """
        plans = self.plans_in_tx(tx, status="invalid", environment=environment)
        return plans if limit is None else plans[:limit]

    def unknown_orders_in_tx(
        self,
        tx: ReadTx,
        *,
        limit: int | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Order, ...]:
        """
        在调用方只读事务快照内列出跟踪中且发送结果未知的原单，供首屏待处理聚合使用。

        :param tx: 调用方活动只读或写事务句柄。
        :param limit: 可选最大返回条数。
        :param environment: 可选交易环境筛选。
        :return: 发送结果未知的跟踪中原单元组。
        """
        return self.store.list_orders(
            tx, reconciliation="tracking", send_state="possibly_sent", environment=environment, limit=limit
        )

    def evidence_orders_in_tx(
        self,
        tx: ReadTx,
        *,
        limit: int | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Order, ...]:
        """
        在调用方只读事务快照内列出等待补录或核对证据的原单，供首屏待处理聚合使用。

        :param tx: 调用方活动只读或写事务句柄。
        :param limit: 可选最大返回条数。
        :param environment: 可选交易环境筛选。
        :return: 待补证据原单元组。
        """
        return self.store.list_orders(tx, reconciliation="needs_evidence", environment=environment, limit=limit)

    def pending_resource_rejections_in_tx(self, tx: ReadTx) -> tuple[PendingResourceRejection, ...]:
        """
        在调用方只读事务快照内列出全部待外层执行资源核对的终端拒单。

        :param tx: 调用方活动只读或写事务句柄。
        :return: 待核对资源拒单元组。
        """
        return self.store.list_pending_resource_rejections(tx)

    def claim_resource_rejection_in_tx(self, tx: WriteTx, order_id: str) -> bool:
        """
        在调用方写事务内尝试认领一笔待核对的资源拒单；已被其他调用者认领或已核对时返回 False。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 被拒本地原单稳定身份。
        :return: 成功认领返回 True，否则返回 False。
        """
        return self.store.claim_resource_rejection(tx, order_id)

    def finish_resource_rejection_in_tx(self, tx: WriteTx, order_id: str, state: Literal["pending", "checked"]) -> None:
        """
        在调用方写事务内回写资源拒单核对后的状态（checked 或可重试时的 pending）。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 被拒本地原单稳定身份。
        :param state: 核对结果对应的状态。
        """
        self.store.update_resource_rejection_state(tx, order_id, state)

    def mark_resource_rejection_checked_in_tx(self, tx: WriteTx, order_id: str) -> None:
        """
        在调用方完整核对提交事务内将对应资源拒单标记为已核对，避免重复补查。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 被拒本地原单稳定身份。
        """
        self.store.update_resource_rejection_state(tx, order_id, "checked")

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

    def _invalidate_unsent_plan(self, tx: WriteTx, plan: Plan, reason: str) -> Plan:
        updated = replace(plan, status="invalid", reason=reason)
        self.store.save_plan(tx, updated)
        return updated

    def cancel_plan(self, plan_id: str) -> Plan:
        """
        取消指定未发计划。已取消的计划按原身份返回相同结果；若发送已取得原单，拒绝时返回原单进度。
        """
        with self.uow.write() as tx:
            plan = self.store.get_plan(tx, plan_id)
            order = self.store.find_order_by_plan(tx, plan_id)
            if order is not None:
                projected = self.project_order_in_tx(tx, order)
                raise Rejected(PlanCancellationConflict("blocked", "已生成原单，请继续核对或申请撤单", order=projected))
            if plan.status == "preview":
                raise Rejected(PlanCancellationConflict("blocked", "预览计划未获提交授权，无需取消"))
            if plan.status in ("pending", "authorized"):
                reason = EXPIRED_REASON if self.clock.now() >= plan.deadline else CANCELLED_REASON
                plan = self._invalidate_unsent_plan(tx, plan, reason)
        if plan.status == "invalid" and plan.reason == CANCELLED_REASON:
            return plan
        raise Rejected(PlanCancellationConflict("expired", plan.reason or "固定计划已失效"))

    def project_order_in_tx(self, tx: ReadTx, order: Order) -> Order:
        """
        为原单填充后端权威操作资格（OrderActions）及精确剩余股数，供全部 HTTP 读/写端点共用。
        """
        today = self.clock.now().astimezone(BEIJING).date()
        origin = self.store.get_order_origin(tx, order.order_id)
        plan = self.store.get_plan(tx, order.plan_id)
        is_unknown = order.reconciliation == "tracking" and order.send_state == "possibly_sent"
        can_query = order.environment == "live" and order.reconciliation != "reconciled"
        can_add_evidence = order.environment == "live" and order.reconciliation != "reconciled"
        can_cancel = False
        cancel_reason: str | None = None
        if order.reconciliation == "reconciled":
            cancel_reason = (
                "模拟原单已终结，不支持撤单" if order.environment == "simulated" else "原单已终结，不支持撤单"
            )
        elif origin.trading_date != today:
            cancel_reason = "非原委托交易日，不支持撤单"
        elif order.environment == "simulated":
            if order.termination != "open":
                cancel_reason = "模拟原单已终结，不支持撤单"
            else:
                can_cancel = True
        else:
            if not order.external_order_id:
                cancel_reason = "缺少券商委托号，请先查询状态或补录证据"
            elif order.cancel_state in ("requested", "confirmed", "unknown"):
                cancel_reason = "撤单请求已提交或结果待核对"
            elif order.termination != "open":
                cancel_reason = "当前原单状态不支持撤单"
            else:
                can_cancel = True

        remaining = order.remaining_shares
        if remaining is None:
            if order.termination in ("filled", "remainder_cancelled", "rejected", "not_sent"):
                remaining = 0
            elif order.termination == "open":
                remaining = max(0, plan.shares - order.filled_shares)

        return replace(
            order,
            remaining_shares=remaining,
            actions=OrderActions(
                can_cancel=can_cancel,
                cancel_blocked_reason=cancel_reason,
                can_query=can_query,
                can_add_evidence=can_add_evidence,
                is_unknown=is_unknown,
            ),
        )

    def project_orders_in_tx(self, tx: ReadTx, orders: Sequence[Order]) -> tuple[Order, ...]:
        """
        在当前事务内批量填充原单操作资格与精确剩余股数。
        """
        return tuple(self.project_order_in_tx(tx, order) for order in orders)

    def project_order(self, order: Order) -> Order:
        """
        在短只读事务内为单笔原单填充操作资格与精确剩余股数。
        """
        with self.uow.read() as tx:
            return self.project_order_in_tx(tx, order)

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
        if p.status == "preview":
            raise Rejected(Problem("unauthorized", p.reason or "固定计划仅供预览，未获提交授权"))
        if p.status not in ("pending", "authorized"):
            raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
        if now >= p.deadline:
            raise Rejected(Problem("expired", EXPIRED_REASON))
        batch = self.store.get_batch(tx, p.batch_id)
        self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now, environment="live")
        self.account_submission_check(tx, p)
        phase_end(now, p.rule)
        sec = p.position.security
        verify_plan_submission_price(sec, p, *data, now)
        self._require_execution_quantity_rule(p, account)

    @staticmethod
    def _require_execution_quantity_rule(p: Plan, account: AccountResources) -> None:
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
        仅在执行层内确认固定计划，不主动回调完整账户核对；完整工作台的按需核对由外层编排驱动。
        重复确认返回原单；提交异常重新读稳定身份，不在异常路径调用 send。

        :param plan_id: 待确认的固定计划身份。
        :return: 关联原单当前进度。
        """
        attempt = self.attempt_stage_plan(plan_id, allow_refresh=False)
        assert isinstance(attempt, StagedOrder)
        return self.dispatch_staged_order(attempt)

    def dispatch_staged_order(
        self,
        attempt: StagedOrder,
        *,
        reconcile: Callable[[str, OrderEvidence], Order] | None = None,
    ) -> Order:
        """
        发送已暂存的原单并应用回报证据；未暂存时直接返回已有原单，结束时释放动作标记。

        :param attempt: 固定计划暂存阶段返回的 StagedOrder。
        :param reconcile: 可选的证据落盘回调；未提供时使用本服务 reconcile_order。
        :return: 更新后的原单。
        """
        if not attempt.staged:
            return attempt.order
        apply_result = reconcile or self.reconcile_order
        try:
            with logger.bind(
                order_id=attempt.order.order_id, plan_id=attempt.plan.plan_id, batch_id=attempt.plan.batch_id
            ):
                logger.info("order.staged")
                evidence = self._send_staged_order(attempt.order.order_id, attempt.plan)
                if evidence is None:
                    return self.get_order(attempt.order.order_id)
                order = apply_result(attempt.order.order_id, evidence)
                logger.info("order.updated", status=order.send_state)
                return order
        finally:
            self._finish_order_action(attempt.order.order_id)

    def _prepare_holding_valuation_prices(
        self, plan: Plan, target_quote: Quote | None = None
    ) -> dict[Security, Decimal] | None:
        if plan.side != "buy":
            return None
        with self.uow.read() as tx:
            units = self.ledger.units(tx, (plan.position.unit_id,))
            if not units or units[0].effective_total_position_pct >= Decimal(1):
                return None
            held = tuple(
                pos.position.security for pos in self.ledger.positions(tx, (plan.position.unit_id,)) if pos.shares > 0
            )
        if not held:
            return {}
        prices: dict[Security, Decimal] = {}
        target_price = _valuation_price(target_quote)
        for sec in held:
            if target_quote is not None and sec == plan.position.security and target_price is not None:
                prices[sec] = target_price
                continue
            try:
                quote = self.market.quote(sec, plan.deadline)
            except Rejected, TimeoutError, OSError:
                continue
            if (px := _valuation_price(quote)) is not None:
                prices[sec] = px
        return prices

    def attempt_stage_plan(self, plan_id: str, *, allow_refresh: bool = False) -> StagedOrder | ResourceCheckDemand:
        """
        校验固定计划、读取行情并在短写事务内创建原单与预占；遇到可按需核对的资产不足或读取阻断时，
        若 allow_refresh 为 True 则返回 ResourceCheckDemand 交由外层编排在原期限内执行完整核对。

        :param plan_id: 固定计划身份。
        :param allow_refresh: 是否允许将资产不足或 AccountRefreshNeeded 转为外层按需核对需求返回。
        :return: 已就绪的 StagedOrder，或待外层按需核对的 ResourceCheckDemand。
        """
        with self.uow.read() as tx:
            existing = self.store.find_order_by_plan(tx, plan_id)
            p = self.store.get_plan(tx, plan_id)
            if existing is not None:
                return StagedOrder(existing, p, False)
        if p.environment == "simulated":
            return self._attempt_stage_simulated(plan_id, p)
        waiting_for_account = False
        try:
            if p.status == "preview":
                raise Rejected(Problem("unauthorized", p.reason or "固定计划仅供预览，未获提交授权"))
            if p.status not in ("pending", "authorized"):
                raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
            if self.clock.now() >= p.deadline:
                raise Rejected(Problem("expired", EXPIRED_REASON))
            if p.status == "authorized":
                with self.uow.read() as tx:
                    batch = self.store.get_batch(tx, p.batch_id)
                    self.gate.require_submission(
                        tx, batch.workflow_id, batch.run_id, self.clock.now(), environment="live"
                    )
            with self.uow.read() as tx:
                units = self.ledger.units(tx, (p.position.unit_id,))
                if units:
                    if units[0].effective_trading_mode == "paused":
                        raise Rejected(Problem("blocked", "交易单元当前处于暂停委托模式"))
                    if p.side == "buy" and units[0].effective_trading_mode == "reduce_only":
                        raise Rejected(Problem("blocked", "交易单元当前处于只减不增模式，禁止买入"))
            waiting_for_account = True
            try:
                with self.uow.read() as tx:
                    self.account_submission_check(tx, p)
            except AccountRefreshNeeded:
                if not allow_refresh:
                    raise
            with self._retry_lock:
                retry_at = self._retry_resources_at.get(plan_id)
            if retry_at is not None and self.clock.now() < retry_at:
                raise Rejected(Problem("read_failed", "等待按需账户证据重试"))
            waiting_for_account = False
            data = self._market_inputs(p.position.security, p.deadline)
            val_prices = self._prepare_holding_valuation_prices(p, data[0])
            waiting_for_account = True
            try:
                order, p, staged = self._stage(plan_id, data, valuation_prices=val_prices)
            except Rejected as exc:
                if allow_refresh and (
                    exc.problem.code == "insufficient_assets" or isinstance(exc, AccountRefreshNeeded)
                ):
                    return ResourceCheckDemand(p, exc)
                raise
        except (Rejected, TimeoutError, OSError) as exc:
            existing_order = self.finalize_confirm_failure(plan_id, exc, waiting_for_account=waiting_for_account)
            return StagedOrder(existing_order, p, False)
        if staged:
            with self._retry_lock:
                self._retry_resources_at.pop(plan_id, None)
        return StagedOrder(order, p, staged)

    def _attempt_stage_simulated(self, plan_id: str, p: Plan) -> StagedOrder:
        """
        在宿主本地校验并提交模拟固定计划；绝不访问实盘账户核对或调用真实交易终端。
        """
        try:
            if p.status == "preview":
                raise Rejected(Problem("unauthorized", p.reason or "固定计划仅供预览，未获提交授权"))
            if p.status not in ("pending", "authorized"):
                raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
            if self.clock.now() >= p.deadline:
                raise Rejected(Problem("expired", EXPIRED_REASON))
            with self.uow.read() as tx:
                batch = self.store.get_batch(tx, p.batch_id)
                self.gate.require_submission(
                    tx, batch.workflow_id, batch.run_id, self.clock.now(), environment="simulated"
                )
                units = self.ledger.units(tx, (p.position.unit_id,))
                if not units or units[0].archived or units[0].environment != "simulated":
                    raise Rejected(Problem("blocked", "模拟单元不存在、已归档或类型不符"))
                if units[0].cycle_id != p.cycle_id:
                    raise Rejected(Problem("blocked", "计划交易环境或模拟周期与单元不符"))
                if units[0].effective_trading_mode == "paused":
                    raise Rejected(Problem("blocked", "交易单元当前处于暂停委托模式"))
                if p.side == "buy" and units[0].effective_trading_mode == "reduce_only":
                    raise Rejected(Problem("blocked", "交易单元当前处于只减不增模式，禁止买入"))
            data = self._market_inputs(p.position.security, p.deadline)
            val_prices = self._prepare_holding_valuation_prices(p, data[0])
            order, saved_plan = self._stage_simulated(plan_id, data, valuation_prices=val_prices)
            return StagedOrder(order, saved_plan, False)
        except (Rejected, TimeoutError, OSError) as exc:
            existing_order = self.finalize_confirm_failure(plan_id, exc, waiting_for_account=False)
            return StagedOrder(existing_order, p, False)

    def _stage_simulated(
        self,
        plan_id: str,
        data: tuple[Quote, SecurityFacts],
        *,
        valuation_prices: Mapping[Security, Decimal] | None = None,
    ) -> tuple[Order, Plan]:
        try:
            with self.uow.write() as tx:
                p = self.store.get_plan(tx, plan_id)
                existing = self.store.find_order_by_plan(tx, plan_id)
                if existing is not None:
                    return existing, p
                now = self.clock.now()
                if p.status == "preview":
                    raise Rejected(Problem("unauthorized", p.reason or "固定计划仅供预览，未获提交授权"))
                if p.status not in ("pending", "authorized"):
                    raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
                if now >= p.deadline:
                    raise Rejected(Problem("expired", EXPIRED_REASON))
                batch = self.store.get_batch(tx, p.batch_id)
                self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now, environment="simulated")
                phase_end(now, p.rule)
                sec = p.position.security
                verify_plan_submission_price(sec, p, *data, now)
                if p.side == "buy":
                    minimum, step, maximum = quantity_rule(sec)
                    if not minimum <= p.shares <= maximum or p.shares % step:
                        raise Rejected(Problem("blocked", "原计划买量不符合单笔申报规则"))
                else:
                    holding = next(
                        (h for h in self.ledger.positions(tx, (p.position.unit_id,)) if h.position == p.position),
                        None,
                    )
                    balance = holding.shares if holding is not None else 0
                    if not sell_quantity(p.shares, balance, sec):
                        raise Rejected(Problem("blocked", "原计划卖量不再符合单笔申报规则"))
                order = Order(
                    uuid4().hex,
                    p.plan_id,
                    None,
                    "not_sent",
                    "accepted",
                    "open",
                    "none",
                    0,
                    Decimal(0),
                    Decimal(0),
                    "tracking",
                    environment="simulated",
                    effective_at=now,
                    remaining_shares=p.shares,
                    waiting_reason=initial_waiting_reason(now),
                )
                self.ledger.reserve(tx, order.order_id, p, None, valuation_prices=valuation_prices)
                self.store.save_order(tx, order)
                self.store.insert_origin(tx, order.order_id, now.astimezone(BEIJING).date())
                quote = data[0]
                if quote.book_stamp is not None:
                    self.store.save_sim_baseline(
                        tx,
                        order.order_id,
                        SimulatedBaseline(
                            quote.bids,
                            quote.asks,
                            quote.book_stamp.sequence,
                            quote.book_stamp.source_time,
                        ),
                    )
                saved_plan = replace(p, status="submitted", reason=None)
                self.store.save_plan(tx, saved_plan)
            return order, saved_plan
        except DatabaseError as exc:
            with self.uow.read() as tx:
                existing = self.store.find_order_by_plan(tx, plan_id)
                if existing is not None:
                    return existing, self.store.get_plan(tx, plan_id)
            raise Rejected(Problem("commit_unknown", "模拟提交事务未确认")) from exc

    def schedule_resource_retry(self, plan_id: str, deadline: datetime) -> None:
        """
        在外层按需账户核对遇到临时读取失败、超时或忙冲突时，为固定计划登记受原期限封顶的重试退避时点。

        :param plan_id: 固定计划身份。
        :param deadline: 固定计划原始截止时点。
        """
        with self._retry_lock:
            self._retry_resources_at[plan_id] = min(deadline, self.clock.now() + _RETRY_DELAY)

    def finalize_confirm_failure(
        self,
        plan_id: str,
        exc: Rejected | TimeoutError | OSError,
        *,
        waiting_for_account: bool,
    ) -> Order:
        """
        按固定计划失败规则更新状态：若并发已生成原单则幂等返回原单，否则按原因保留 authorized 或置为 invalid 后抛出 Rejected。

        :param plan_id: 固定计划身份。
        :param exc: 本阶段捕获的业务拒绝或外部读取异常。
        :param waiting_for_account: 异常是否发生在账户证据校验或核对阶段。
        :return: 仅当并发路径已落盘原单时返回该原单；其余情况抛出 Rejected。
        """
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
                            self.gate.require_submission(
                                tx, batch.workflow_id, batch.run_id, now, environment=old.environment
                            )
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
            raise error
        raise error from exc

    def _send_staged_order(self, order_id: str, plan: Plan) -> OrderEvidence | None:
        # 第三方发送可能抛任意异常，原单已持久化，只查不重发。
        outcome = capture_untrusted(
            lambda: self.terminal.send(order_id, plan, plan.deadline),
            on_failure=lambda _: logger.exception("order.send_unknown"),
            catch_system_exit=False,
        )
        return outcome.value

    def _reserve_live_submission(
        self,
        tx: WriteTx,
        order_id: str,
        plan: Plan,
        account: AccountResources,
        *,
        valuation_prices: Mapping[Security, Decimal] | None = None,
    ) -> None:
        self.ledger.reserve(tx, order_id, plan, account, valuation_prices=valuation_prices)

    def _stage(
        self,
        plan_id: str,
        data: tuple[Quote, SecurityFacts],
        *,
        valuation_prices: Mapping[Security, Decimal] | None = None,
    ) -> tuple[Order, Plan, bool]:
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
                    environment="live",
                )
                self._reserve_live_submission(tx, order.order_id, p, account, valuation_prices=valuation_prices)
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
            val_prices = self._prepare_holding_valuation_prices(plan)
            with self.uow.read() as tx:
                now = self.clock.now()
                current = self.store.get_plan(tx, plan.plan_id)
                order = self.store.get_order(tx, order_id)
                if current.status != "submitted" or order.reconciliation == "reconciled" or now >= plan.deadline:
                    raise Rejected(Problem("blocked", "固定计划或原单已失效，未发送"))
                batch = self.store.get_batch(tx, plan.batch_id)
                self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now, environment=plan.environment)
                self.account_submission_check(tx, plan)
                phase_end(now, plan.rule)
                account = self.submission_resources(tx, exclude_order_id=order_id)
                account = self.ledger.check_reserved_submission(
                    tx, order_id, plan, account, valuation_prices=val_prices
                )
                self._require_execution_quantity_rule(plan, account)
        except DatabaseError as exc:
            raise Rejected(Problem("read_failed", "发送许可已失效，未发送")) from exc

    def observe_terminal(
        self, order_id: str, evidence: OrderEvidence, query_key: str | None = None
    ) -> tuple[Order, bool]:
        """
        保存外部直接查询取得的终端观察；已核清原单出现矛盾证据时不入账、不保存，原单保持已核清。
        本方法不回调账户阻断或完整核对；外层编排需通过 observe_collection_in_tx 接收拒单核对需求。

        :param order_id: 本地原单稳定身份。
        :param evidence: 结构化原单证据。
        :param query_key: 已登记的手动查询键；用于复核丢失的提交回执。
        :return: 当前原单，以及本次观察是否与已核清事实矛盾。
        """
        try:
            with self.uow.write() as tx:
                observation = self.observe_collection_in_tx(tx, order_id, evidence, None, query_key=query_key)
        except DatabaseError as exc:
            with self.uow.read() as tx:
                recovered = self.recover_committed_evidence_in_tx(tx, order_id, evidence, query_key=query_key)
            if recovered is None:
                raise Rejected(Problem("commit_unknown", "原单查询证据提交未确认")) from exc
            return recovered, False
        self.notify_order_events_committed()
        return observation.order, observation.conflict

    def observe_collection_in_tx(
        self,
        tx: WriteTx,
        order_id: str,
        evidence: OrderEvidence,
        expected_revision: int | None,
        *,
        activity_started: datetime | None = None,
        query_key: str | None = None,
    ) -> CollectionObservation:
        """
        在调用方写事务内以 SAVEPOINT 应用单笔原单观察并返回当前资源版本及潜在资源拒单核对需求；
        不自行提交事务，也不回调账户阻断或完整核对。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单稳定身份。
        :param evidence: 终端活动或单笔查询得到的结构化原单证据。
        :param expected_revision: 可选预期资源版本；不一致时拒绝以避免并发变动覆盖。
        :param activity_started: 可选本轮活动读取开始时点，用于忽略读取开始后发起的新动作。
        :param query_key: 已登记的手动查询键；存在时同事务保存查询结果身份。
        :return: 包含更新后原单、冲突标记、当前资源版本与可选资源拒单核对需求的结构化结果。
        """
        if expected_revision is not None and resource_revision(tx) != expected_revision:
            raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
        order = self.store.get_order(tx, order_id)
        if activity_started is not None and not self.activity_covers(order_id, activity_started):
            return CollectionObservation(order, False, resource_revision(tx), None)
        try:
            with tx.savepoint("terminal_observation"):
                notifications: list[OrderLifecycleNotification] = []
                observed = apply_evidence(
                    tx,
                    self.store,
                    self.ledger,
                    order_id,
                    evidence,
                    self.clock.now(),
                    None,
                    refresh_observation=True,
                    notifications=notifications,
                )
                demand = self._record_resource_rejection(tx, observed, evidence)
                if query_key is not None:
                    self.store.complete_query_command(tx, order_id, query_key, evidence.evidence_id)
                self._notify_order_events_in_tx(tx, notifications)
                return CollectionObservation(observed, False, resource_revision(tx), demand)
        except Rejected as exc:
            if exc.problem.code != "invalid" or order.reconciliation != "reconciled":
                raise
            return CollectionObservation(order, True, resource_revision(tx), None)

    def observe_collection(
        self,
        order_id: str,
        evidence: OrderEvidence,
        expected_revision: int | None,
        *,
        activity_started: datetime | None = None,
    ) -> CollectionObservation:
        """
        在独立写事务内保存采集阶段的原单观察并返回本次变动后的资源版本及潜在资源拒单核对需求；
        本方法不回调账户阻断或完整核对，避免在账户采集持锁期间重入核对。

        :param order_id: 本地原单稳定身份。
        :param evidence: 终端活动或单笔查询得到的结构化原单证据。
        :param expected_revision: 可选预期资源版本；不一致时拒绝以避免并发变动覆盖。
        :param activity_started: 可选本轮活动读取开始时点，用于忽略读取开始后发起的新动作。
        :return: 包含更新后原单、冲突标记、当前资源版本与可选资源拒单核对需求的结构化结果。
        """
        with self.uow.write() as tx:
            return self.observe_collection_in_tx(
                tx,
                order_id,
                evidence,
                expected_revision,
                activity_started=activity_started,
            )

    def query_order_evidence_for_collection(self, order_id: str, *, deadline: datetime | None = None) -> OrderEvidence:
        """
        供账户采集阶段在数据库事务之外单笔查询尚未取得外部合同编号的未决原单；失败时返回带来源日期的未知证据。

        :param order_id: 本地原单稳定身份。
        :param deadline: 可选本次查询截止时点。
        :return: 结构化原单证据。
        """
        order = self.get_order(order_id)
        end = deadline or self.clock.now() + timedelta(seconds=5)
        return self._query_terminal_or_unknown(order, end)

    def query_order_for_collection(self, order_id: str, *, deadline: datetime | None = None) -> CollectionObservation:
        """
        供账户采集阶段对尚未取得外部合同编号的未决原单执行无回调单笔查询并落盘观察；
        终端查询在数据库事务之外完成，返回结构化观察结果及潜在资源拒单需求，不持采集锁回调核对。

        :param order_id: 本地原单稳定身份。
        :param deadline: 可选本次查询截止时点。
        :return: 结构化采集观察结果。
        """
        evidence = self.query_order_evidence_for_collection(order_id, deadline=deadline)
        return self.observe_collection(order_id, evidence, None)

    def apply_order_evidence_in_tx(
        self,
        tx: WriteTx,
        order_id: str,
        evidence: OrderEvidence,
        *,
        key: str | None = None,
    ) -> tuple[Order, ResourceRejectionDemand | None]:
        """
        在调用方写事务内将原单证据、成交、预占释放与资源拒单登记原子应用，不自行提交或回调账户核对。

        :param tx: 调用方活动写事务句柄。
        :param order_id: 本地原单稳定身份。
        :param evidence: 结构化原单证据。
        :param key: 可选幂等命令键；存在时视为人工补录证据，不登记终端资源拒单核对。
        :return: (更新后的原单, 可选的资源拒单核对需求)。
        """
        current = self.store.get_order(tx, order_id)
        if current.environment == "simulated":
            raise Rejected(Problem("blocked", "模拟委托不支持实盘终端核对或补录证据"))
        notifications: list[OrderLifecycleNotification] = []
        result = apply_evidence(
            tx, self.store, self.ledger, order_id, evidence, self.clock.now(), key, notifications=notifications
        )
        demand = self._record_resource_rejection(tx, result, evidence) if key is None else None
        self._notify_order_events_in_tx(tx, notifications)
        return result, demand

    def recover_committed_evidence_in_tx(
        self,
        tx: ReadTx,
        order_id: str,
        evidence: OrderEvidence,
        *,
        key: str | None = None,
        query_key: str | None = None,
    ) -> Order | None:
        """
        提交异常后在只读事务内复核证据或查询结果身份，避免盲目重复记账。

        :param tx: 调用方活动只读事务句柄。
        :param order_id: 本地原单稳定身份。
        :param evidence: 待复核的结构化原单证据。
        :param key: 可选人工补录幂等键；提供时核验该命令的收据。
        :param query_key: 可选手动查询键；提供时核验该查询是否已提交此观察。
        :return: 已确认提交时返回当前原单，否则返回 None。
        """
        if query_key is not None:
            committed = self.store.query_result_identity(tx, order_id, query_key) == evidence.evidence_id
        elif key is not None:
            committed = self.store.find_evidence_command(tx, order_id, key) == evidence
        else:
            committed = self.store.find_evidence(tx, evidence.evidence_id) == evidence
        return self.store.get_order(tx, order_id) if committed else None

    def reconcile_order(self, order_id: str, evidence: OrderEvidence, key: str | None = None) -> Order:
        """
        将结构化原单证据、成交、预占和账本变化作为单个事务提交；
        提交异常后按稳定证据身份只读复核，不盲目重复记账，且不回调账户核对。
        """
        try:
            with self.uow.write() as tx:
                result, _ = self.apply_order_evidence_in_tx(tx, order_id, evidence, key=key)
        except DatabaseError as exc:
            with self.uow.read() as tx:
                recovered = self.recover_committed_evidence_in_tx(tx, order_id, evidence, key=key)
            if recovered is None:
                raise Rejected(Problem("commit_unknown", "原单证据提交未确认，未盲目重复记账")) from exc
            result = recovered
        self.notify_order_events_committed()
        return result

    def _record_resource_rejection(
        self, tx: WriteTx, result: Order, evidence: OrderEvidence
    ) -> ResourceRejectionDemand | None:
        if not evidence.resource_rejected or result.termination != "rejected":
            return None
        if not self.store.record_resource_rejection(tx, result.order_id):
            return None
        plan = self.store.get_plan(tx, result.plan_id)
        return ResourceRejectionDemand(result.order_id, plan)

    def _query_terminal_or_unknown(self, order: Order, end: datetime) -> OrderEvidence:
        outcome = capture_untrusted(
            lambda: self.terminal.query(order, end),
            catch_system_exit=False,
        )
        if outcome.failure is None:
            assert outcome.value is not None
            return outcome.value
        _, day = self.origin(order.order_id)
        return OrderEvidence(
            uuid4().hex,
            order.order_id,
            order.external_order_id,
            self.clock.now(),
            day,
            "原单查询未能取得终端证据",
            "unknown",
            None,
            None,
            (),
        )

    def _fetch_query_evidence(self, order: Order, deadline: datetime, *, manual: bool) -> OrderEvidence:
        if not manual:
            return self._query_terminal_or_unknown(order, deadline)
        try:
            return self.terminal.query(order, deadline)
        except Rejected:
            raise
        except Exception as exc:
            raise Rejected(Problem("read_failed", "本次未能核实原单委托与成交")) from exc

    def execute_query_order(
        self,
        order_id: str,
        key: str | None = None,
        *,
        deadline: datetime | None = None,
        observe: Callable[[str, OrderEvidence, str | None], tuple[Order, bool]] | None = None,
    ) -> Order:
        """
        在数据库事务之外查询单笔原单证据并通过观察回调落盘；手动查询失败仅回滚查询键并提示，不新增券商证据。

        :param order_id: 本地原单稳定身份。
        :param key: 可选人工查询幂等键。
        :param deadline: 可选查询截止时点。
        :param observe: 可选的终端观察落盘回调；未提供时使用本服务 observe_terminal。
        :return: 查询并应用证据后的原单。
        """
        apply_observation = observe or self.observe_terminal
        end = deadline or self.clock.now() + timedelta(seconds=5)
        current = self.get_order(order_id)
        if current.environment == "simulated":
            return current
        if key is not None:
            with self.uow.write() as tx:
                should_query = self.store.try_record_query_command(tx, order_id, key)
                order = self.store.get_order(tx, order_id)
            if not should_query:
                return order
            try:
                evidence = self._fetch_query_evidence(order, end, manual=True)
                result, conflict = apply_observation(order_id, evidence, key)
                if conflict:
                    raise Rejected(Problem("insufficient_evidence", "新证据与已核对结果冲突，请人工核对"))
                return result
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise
                with self.uow.write() as tx:
                    self.store.delete_query_command(tx, order_id, key)
                raise Rejected(replace(exc.problem, message=f"{exc.problem.message}；本次未更新原单")) from exc
        order = self.get_order(order_id)
        evidence = self._fetch_query_evidence(order, end, manual=False)
        return apply_observation(order_id, evidence, None)[0]

    def query_order(self, order_id: str, key: str | None = None, *, deadline: datetime | None = None) -> Order:
        """
        按原单身份查询，期限独立于已失效的计划。手动查询失败仅提示，不新增券商证据；后台补查保留原语义。
        """
        return self.execute_query_order(order_id, key, deadline=deadline)

    def execute_cancel_order(
        self,
        order_id: str,
        key: str,
        *,
        reconcile: Callable[[str, OrderEvidence], Order] | None = None,
    ) -> Order:
        """
        申请撤单：先在短写事务登记请求，再在事务外调用终端，最后经证据回调落盘；未知结果不重发、不释放余量。

        :param order_id: 本地原单稳定身份。
        :param key: 撤单幂等键。
        :param reconcile: 可选的证据落盘回调；未提供时使用本服务 reconcile_order。
        :return: 更新后的原单。
        """
        now = self.clock.now()
        plan, day = self.origin(order_id)
        open_day = self.market.trading_day(now.astimezone(BEIJING).date()) == "open"
        if plan.environment == "simulated":
            with self.uow.write() as tx:
                order = self.store.get_order(tx, order_id)
                if self.store.has_cancel_command(tx, order_id, key):
                    return order
                cancel_now = self.clock.now()
                if order.reconciliation == "reconciled":
                    raise Rejected(Problem("blocked", "模拟原单已终结，不支持撤单"))
                if not open_day or day != cancel_now.astimezone(BEIJING).date():
                    raise Rejected(Problem("blocked", "非原委托交易日，不支持撤单"))
                if not cancellable(cancel_now):
                    raise Rejected(Problem("blocked", cancel_rejection_reason(cancel_now)))
                self.store.record_cancel_command(tx, order_id, key)
                self.ledger.release_remainder(tx, order_id)
                cancelled = replace(
                    order,
                    termination="remainder_cancelled",
                    cancel_state="confirmed",
                    reconciliation="reconciled",
                    remaining_shares=0,
                    waiting_reason=None,
                )
                self.store.save_order(tx, cancelled)
                batch = self.store.get_batch(tx, plan.batch_id)
                intent_ids = set(plan.intent_ids)
                node_ids = tuple(
                    dict.fromkeys((plan.main_node_id, *(i.node_id for i in batch.intents if i.intent_id in intent_ids)))
                )
                self._notify_order_events_in_tx(
                    tx,
                    (
                        OrderTerminalNotification(
                            order=cancelled,
                            plan=plan,
                            workflow_id=batch.workflow_id,
                            node_ids=node_ids,
                            event_time=cancel_now,
                        ),
                    ),
                )
            self.notify_order_events_committed()
            return cancelled
        should_send = False
        with self.uow.write() as tx:
            order = self.store.get_order(tx, order_id)
            if not self.store.has_cancel_command(tx, order_id, key):
                if (
                    order.reconciliation == "reconciled"
                    or not order.external_order_id
                    or not open_day
                    or day != now.astimezone(BEIJING).date()
                    or not cancellable(self.clock.now())
                ):
                    raise Rejected(Problem("blocked", "当前时段、原单状态或身份不支持撤单"))
                if order.cancel_state not in ("unknown", "requested", "confirmed"):
                    self.store.record_cancel_command(tx, order_id, key)
                    order = replace(order, cancel_state="requested")
                    self.store.save_order(tx, order)
                    self._start_order_action(order_id)
                    should_send = True
        if not should_send:
            return order
        apply_result = reconcile or self.reconcile_order
        try:
            cancel_outcome = capture_untrusted(
                lambda: self.terminal.cancel(order, now + timedelta(seconds=5)),
                catch_system_exit=False,
            )
            evidence: OrderEvidence | None = cancel_outcome.value
            denied = isinstance(cancel_outcome.failure, Rejected) and cancel_outcome.failure.problem.code in (
                "unsupported",
                "blocked",
            )
            if evidence is None:
                with self.uow.write() as tx:
                    current = self.store.get_order(tx, order_id)
                    if current.cancel_state == "requested":
                        current = replace(current, cancel_state="rejected" if denied else "unknown")
                        self.store.save_order(tx, current)
                    return current
            return apply_result(order_id, evidence)
        finally:
            self._finish_order_action(order_id)

    def run_trade_evidence_in_tx(self, tx: ReadTx, run_id: str) -> RunTradeEvidence:
        """
        在调用方只读事务快照内汇总指定工作流轮次的计划、跳过裁决、原单、成交及受长期保护证券集合。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param run_id: 工作流轮次标识。
        :return: 本轮在执行域的完整交易证据汇总。
        """
        plans: list[Plan] = []
        skips: list[tuple[Intent, PlanningSkip]] = []
        orders: list[tuple[Plan, Order]] = []
        fills: list[tuple[Plan, BookedFill]] = []
        protected: set[tuple[str, str]] = set()
        for batch in self.store.list_batches(tx, run_id=run_id):
            intents_by_id = {intent.intent_id: intent for intent in batch.intents}
            for plan in self.store.list_plans(tx, batch_id=batch.batch_id):
                plans.append(plan)
                sec = plan.position.security
                order = self.store.find_order_by_plan(tx, plan.plan_id)
                if plan.status != "preview" or order is not None:
                    protected.add((sec.market, sec.code))
                if order is not None:
                    orders.append((plan, order))
                    fills.extend((plan, fill) for fill in self.store.list_fills(tx, order_id=order.order_id))
            for skip in self.store.list_batch_skips(tx, batch.batch_id, exclude_reason=PLANNED_REASON):
                intent = intents_by_id.get(skip.intent_id)
                if intent is not None:
                    skips.append((intent, skip))
        return RunTradeEvidence(
            plans=tuple(plans),
            skips=tuple(skips),
            orders=tuple(orders),
            fills=tuple(fills),
            protected_securities=frozenset(protected),
        )

    def open_orders_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]:
        """
        在调用方只读事务快照内查询未终结在途委托的结构化明细，供工作流交易事实与在途撤单共用。
        """
        return self.store.list_open_orders(
            tx,
            unit_ids=unit_ids,
            workflow_id=workflow_id,
            side=side,
            active_cycles=active_cycles,
        )

    def trade_fills_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_id: str,
        environment: TradingEnvironment | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecord, ...]:
        """
        在调用方只读事务快照内按入账倒序返回指定单元及当前周期的已入账成交事实，供交易事实指标统一统计。
        """
        return self.list_fill_records_in_tx(
            tx,
            fee_by_fill={},
            environment=environment,
            unit_id=unit_id,
            cycle_id=cycle_id,
        )

    def cancel_order(self, order_id: str, key: str) -> Order:
        """
        仅申请撤单；先记请求，再在事务外调用终端。撤单结果未知不重发、不释放余量。
        """
        return self.execute_cancel_order(order_id, key, reconcile=self.cancel_reconciler)

    def prepare_simulated_retries(self) -> tuple[Plan, ...]:
        """
        在单次短写事务内落盘到期未发计划，并返回待本地提交的模拟已授权计划，不依赖实盘终端或账户状态。

        :return: 待提交的模拟已授权固定计划元组。
        """
        with self.uow.write() as tx:
            self._expire(tx, self.clock.now())
            return self.store.list_plans(tx, status="authorized", environment="simulated")

    def has_simulated_work(self) -> bool:
        """
        返回是否有待本地提交的模拟已授权计划，供宿主无需等待实盘核对即可唤醒提交。
        """
        with self.uow.read() as tx:
            return bool(self.store.list_plans(tx, status="authorized", environment="simulated"))

    def prepare_authorized_retries(self) -> tuple[tuple[Plan, ...], tuple[PendingResourceRejection, ...]]:
        """
        在单次短写事务内落盘到期未发计划，并返回待重试的已授权计划与待核对的终端资源拒单列表。

        :return: (已授权待发计划元组, 待核对资源拒单元组)。
        """
        with self.uow.write() as tx:
            self._expire(tx, self.clock.now())
            waiting = self.store.list_plans(tx, status="authorized")
            rejections = self.store.list_pending_resource_rejections(tx)
        return waiting, rejections

    def retry_waiting_plans(
        self,
        plans: Sequence[Plan],
        *,
        confirm: Callable[[str], Order] | None = None,
    ) -> None:
        """
        在原期限内逐笔重试尚未发送的已授权固定计划；仅传播 commit_unknown，其余业务拒绝留待后续周期。

        :param plans: 待重试的已授权计划序列。
        :param confirm: 可选的计划确认回调；未提供时使用本服务 confirm_plan。
        """
        confirm_plan = confirm or self.confirm_plan
        for plan in plans:
            try:
                confirm_plan(plan.plan_id)
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise

    def retry_authorized_plans(self) -> None:
        """
        在原期限内仅于执行层重试尚未发送的已授权计划；完整工作台的资源拒单补查与按需核对由外层编排驱动。
        """
        waiting, _rejections = self.prepare_authorized_retries()
        self.retry_waiting_plans(waiting)

    def has_pending_work(self) -> bool:
        """
        返回是否有待提交的授权计划或待补查的资源拒单，供宿主决定是否运行后台任务。
        """
        with self.uow.read() as tx:
            return bool(self.store.list_plans(tx, status="authorized") or self.store.has_pending_resource_rejection(tx))

    def recover(self) -> None:
        """
        重启失效所有未发计划，恢复既有原单与预占：实盘原单继续由启动账户核对恢复证据，
        模拟原单按同日恢复或跨日终结规则处理，不重放也不补算历史行情或竞价。
        """
        now = self.clock.now()
        with self.uow.write() as tx:
            self.store.prune_commands(tx, now.astimezone(BEIJING).date())
            self.store.reset_checking_resource_rejections(tx)
            for p in self.store.list_unsent_plans(tx):
                self.store.save_plan(tx, replace(p, status="invalid", reason="重启后原计划失效"))
            recover_simulated_orders(tx, self.store, self.ledger, now, on_startup=True)
