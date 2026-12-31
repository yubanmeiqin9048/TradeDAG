"""
交易域最外层编排器 TradingCoordinator：无锁三阶段编排（prepare_tx -> external_io -> apply_evidence_tx）与跨模块短事务协调，
彻底消除旧装配层的可变属性回填与闭包循环依赖。
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime
from decimal import Decimal
from threading import Lock

from tradedag_sdk.types import Clock, Problem, Rejected

from tradedag.kernel.tx import ReadTx, UnitOfWork
from tradedag.trading.account.reconciliation import AccountCollection
from tradedag.trading.account.service import AccountService
from tradedag.trading.execution.service import (
    STORAGE_ERRORS,
    ResourceCheckDemand,
    ResourceRejectionDemand,
    StagedOrder,
    WorkbenchExecution,
)
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import AccountReconciliation, AllocationView, Order, TerminalOrderEvidence, Unit
from tradedag.trading.planning.planner import EXPIRED_REASON
from tradedag.trading.venues import TerminalDispatchHooks


class TradingCoordinator:
    """
    无下层回调环的交易域编排器。

    负责三类职责：
    1. 在事务与采集锁之外编排账户完整核对、固定计划按需核对、发单/撤单/查询与资源拒单补查；
    2. 按调用构造不可变 TerminalDispatchHooks 传入执行层与终端场所，零可变属性回填；
    3. 在单个短写事务内编排跨账本与执行域的原子命令（如归档/删除单元、模拟周期重置）。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        clock: Clock,
        ledger: WorkbenchLedger,
        account: AccountService,
        execution: WorkbenchExecution,
        collection: AccountCollection,
        *,
        workflow_unit_references: Callable[[ReadTx, str], tuple[str, ...]] | None = None,
    ) -> None:
        self.uow = uow
        self.clock = clock
        self.ledger = ledger
        self.account = account
        self.execution = execution
        self.collection = collection
        self._workflow_unit_references = workflow_unit_references
        self._confirm_lock = Lock()
        self._confirmations: dict[str, Future[Order]] = {}

    def dispatch_hooks(self) -> TerminalDispatchHooks:
        """
        返回当前编排器组装的不可变终端调用钩子集合。
        """
        return TerminalDispatchHooks(
            permit_send=self.execution.permit_send,
            on_dispatch=self.execution.mark_dispatched,
            on_identity_failed=self.collection.identity_failed,
        )

    def _external_unit_references(self, tx: ReadTx, unit_id: str) -> tuple[str, ...]:
        refs: list[str] = []
        if self._workflow_unit_references is not None:
            refs.extend(self._workflow_unit_references(tx, unit_id))
        refs.extend(self.execution.unit_references(tx, unit_id))
        return tuple(refs)

    def archive_unit(self, unit_id: str) -> Unit:
        """
        在同一短写事务内汇总工作流与执行域对目标单元的活动引用并归档单元，不删除历史。
        """
        with self.uow.write() as tx:
            refs = self._external_unit_references(tx, unit_id)
            return self.ledger.archive_unit_in_tx(tx, unit_id, external_references=refs)

    def delete_unit(self, unit_id: str) -> None:
        """
        在同一短写事务内校验工作流、执行域与账本无活动占用及历史记录后删除空交易单元。
        """
        with self.uow.write() as tx:
            refs = self._external_unit_references(tx, unit_id)
            self.ledger.delete_unit_in_tx(tx, unit_id, external_references=refs)

    def reset_simulation_cycle(self, unit_id: str, cycle_id: str, initial_cash: Decimal) -> Unit:
        """
        在同一短写事务内终结旧模拟周期在执行域的未发计划与开放模拟原单，并释放账本预占、开启空仓且暂停提交的新周期。
        """
        with self.uow.write() as tx:
            self.ledger.require_active_simulation(tx, unit_id, cycle_id)
            at = self.clock.now()
            self.execution.end_simulation_cycle(tx, unit_id, cycle_id)
            return self.ledger.reset_simulation_cycle_in_tx(tx, unit_id, cycle_id, initial_cash, at=at)

    def refresh_account(self) -> AccountReconciliation:
        """
        触发一次主动完整账户核对，与同日同连接的在途完整核对共享结果。
        """
        return self.collection.reconcile()

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
        """
        确认资产归属前在事务外执行完整账户核对，并在短写事务内重验当前基准、阻断与未分配资产；重复确认幂等返回。
        """
        view = self.account.get_allocation(allocation_id)
        if view.status == "confirmed":
            return view
        result = self.collection.reconcile()
        with self.uow.write() as tx:
            view = self.account.get_allocation_in_tx(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self.collection.require_allocation(tx, result)
            fresh = result.snapshot
            assert fresh is not None
            return self.account.commit_confirmed_allocation(tx, allocation_id, fresh.account_snapshot_id)

    def confirm_plan(self, plan_id: str) -> Order:
        """
        确认固定交易计划；并发同计划共享单次在途确认，资产不足或可重试阻断时在原期限内执行按需完整核对。
        """
        with self._confirm_lock:
            pending = self._confirmations.get(plan_id)
            leader = pending is None
            if pending is None:
                pending = self._confirmations[plan_id] = Future()
        if not leader:
            with self.uow.read() as tx:
                existing = self.execution.find_order_by_plan_in_tx(tx, plan_id)
                if existing is not None:
                    return existing
                deadline = self.execution.get_plan_in_tx(tx, plan_id).deadline
            try:
                return pending.result(timeout=max(0, (deadline - self.clock.now()).total_seconds()))
            except TimeoutError as exc:
                raise Rejected(Problem("timeout", "固定计划期限内未等到确认结果")) from exc
        try:
            result = self._confirm_plan_once(plan_id)
            pending.set_result(result)
            return result
        except Exception as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._confirm_lock:
                del self._confirmations[plan_id]

    def _confirm_plan_once(self, plan_id: str) -> Order:
        attempt = self.execution.attempt_stage_plan(plan_id, allow_refresh=True)
        if isinstance(attempt, ResourceCheckDemand):
            try:
                self.collection.check_resources(attempt.plan, attempt.plan.deadline)
            except Rejected as read_error:
                if read_error.problem.code in ("read_failed", "timeout", "busy"):
                    self.execution.schedule_resource_retry(plan_id, attempt.plan.deadline)
                return self.execution.finalize_confirm_failure(plan_id, read_error, waiting_for_account=True)
            if self.clock.now() >= attempt.plan.deadline:
                return self.execution.finalize_confirm_failure(
                    plan_id, Rejected(Problem("expired", EXPIRED_REASON)), waiting_for_account=True
                )
            retry_attempt = self.execution.attempt_stage_plan(plan_id, allow_refresh=False)
            assert isinstance(retry_attempt, StagedOrder)
            attempt = retry_attempt
        return self.execution.dispatch_staged_order(
            attempt,
            reconcile=self.reconcile_order,
            hooks=self.dispatch_hooks(),
        )

    def reconcile_order(self, order_id: str, evidence: TerminalOrderEvidence, key: str | None = None) -> Order:
        """
        在单次短写事务内应用原单证据与拒单阻断，提交或回执丢失恢复后在事务与采集锁之外处理终端资源拒单核对需求。
        """
        demand: ResourceRejectionDemand | None = None
        try:
            with self.uow.write() as tx:
                result, demand = self.execution.apply_order_evidence_in_tx(tx, order_id, evidence, key=key)
                if demand is not None:
                    self.collection.block_rejected_resource_in_tx(tx, demand.plan)
        except STORAGE_ERRORS as exc:
            with self.uow.read() as tx:
                recovered = self.execution.recover_committed_evidence_in_tx(tx, order_id, evidence, key=key)
            if recovered is None:
                raise Rejected(Problem("commit_unknown", "原单证据提交未确认，未盲目重复记账")) from exc
            result = recovered
        if demand is not None:
            self.collection.resolve_resource_rejection(demand.order_id, demand.plan)
        self.execution.notify_order_events_committed()
        return result

    def observe_terminal(
        self, order_id: str, evidence: TerminalOrderEvidence, query_key: str | None = None
    ) -> tuple[Order, bool]:
        """
        在短写事务内保存直接查询取得的终端观察、潜在拒单阻断与待核对拒单；不同步触发完整账户采集。
        """
        try:
            with self.uow.write() as tx:
                observation = self.execution.observe_collection_in_tx(tx, order_id, evidence, None, query_key=query_key)
                if observation.rejection_demand is not None:
                    self.collection.block_rejected_resource_in_tx(tx, observation.rejection_demand.plan)
        except STORAGE_ERRORS as exc:
            with self.uow.read() as tx:
                recovered = self.execution.recover_committed_evidence_in_tx(tx, order_id, evidence, query_key=query_key)
            if recovered is None:
                raise Rejected(Problem("commit_unknown", "原单查询证据提交未确认")) from exc
            return recovered, False
        self.execution.notify_order_events_committed()
        return observation.order, observation.conflict

    def query_order(self, order_id: str, key: str | None = None, *, deadline: datetime | None = None) -> Order:
        """
        在数据库事务之外查询单笔原单证据，通过外层编排落盘；遇到资源拒单时只登记阻断与待核对状态，不同步采集账户。
        """
        return self.execution.execute_query_order(
            order_id,
            key,
            deadline=deadline,
            observe=self.observe_terminal,
            hooks=self.dispatch_hooks(),
        )

    def cancel_order(self, order_id: str, key: str) -> Order:
        """
        申请撤单：短写事务先记请求，事务外调用终端，结果经外层编排落盘；未知结果不重发、不释放余量。
        """
        return self.execution.execute_cancel_order(
            order_id,
            key,
            reconcile=self.reconcile_order,
            hooks=self.dispatch_hooks(),
        )

    def retry_simulated_plans(self) -> None:
        """
        在宿主本地提交已授权的模拟固定计划，独立于实盘终端连接与账户核对状态。
        """
        waiting = self.execution.prepare_simulated_retries()
        self.execution.retry_waiting_plans(waiting, confirm=self.confirm_plan)

    def retry_authorized_plans(self) -> None:
        """
        先在锁外逐笔处理待补查的终端资源拒单，再在原期限内重试尚未发送的已授权固定计划。
        """
        waiting, rejections = self.execution.prepare_authorized_retries()
        for rejection in rejections:
            self.collection.resolve_resource_rejection(rejection.order_id, rejection.plan)
        self.execution.retry_waiting_plans(waiting, confirm=self.confirm_plan)

    def collect(self) -> tuple[Order, ...]:
        """
        执行一轮原单活动跟踪，释放采集锁后再处理外部成交、证据矛盾与资源拒单触发的完整核对需求。
        """
        outcome = self.collection.collect_tracking()
        self.collection.handle_tracking_follow_up(outcome)
        self.execution.notify_order_events_committed()
        return outcome.orders


__all__ = [
    "TradingCoordinator",
]
