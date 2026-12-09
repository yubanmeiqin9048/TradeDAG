"""
最外层工作台编排：在事务与采集锁之外协调账户完整核对、固定计划按需核对、资源拒单补查与归属确认。
"""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import replace
from datetime import datetime, timedelta
from sqlite3 import DatabaseError
from threading import Lock

from account.reconciliation import AccountCollection, ScopeKey
from account.service import AccountService
from contracts.common import Clock, Problem, Rejected
from contracts.execution import Order, OrderEvidence
from contracts.ledger import AccountReconciliation
from contracts.runtime import UnitOfWork
from execution_rules.planning import EXPIRED_REASON
from execution_rules.service import ResourceCheckDemand, StagedOrder, WorkbenchExecution
from management.forms import AllocationView


class WorkbenchOrchestrator:
    """
    无下层回调的最外层业务编排器。

    下层模块只负责各自域的短事务状态变更并向上返回结构化核对需求；本类在结束当前阶段、
    释放数据库事务与账户采集锁之后，按既有时序执行完整核对、资源补查与重试。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        clock: Clock,
        account: AccountService,
        execution: WorkbenchExecution,
        collection: AccountCollection,
    ) -> None:
        self.uow = uow
        self.clock = clock
        self.account = account
        self.execution = execution
        self.collection = collection
        self._confirm_lock = Lock()
        self._confirmations: dict[str, Future[Order]] = {}

    def refresh_account(self) -> AccountReconciliation:
        """
        触发一次主动完整账户核对，与同日同连接的在途完整核对共享结果。

        :return: 本轮完整核对结果。
        """
        return self.collection.reconcile()

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
        """
        确认资产归属前在事务外执行完整账户核对，并在短写事务内重验当前基准、阻断与未分配资产；重复确认幂等返回。

        :param allocation_id: 待确认的归属预览身份。
        :return: 已确认的 AllocationView。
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

        :param plan_id: 固定计划身份。
        :return: 关联原单当前进度。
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
        if not attempt.staged:
            return attempt.order
        try:
            evidence = self.execution.send_staged_order(attempt.order.order_id, attempt.plan)
            if evidence is None:
                return self.execution.get_order(attempt.order.order_id)
            return self.reconcile_order(attempt.order.order_id, evidence)
        finally:
            self.execution.finish_order_action(attempt.order.order_id)

    def reconcile_order(self, order_id: str, evidence: OrderEvidence, key: str | None = None) -> Order:
        """
        在单次短写事务内应用原单证据与拒单阻断，提交后在事务与采集锁之外处理终端资源拒单核对需求。

        :param order_id: 本地原单稳定身份。
        :param evidence: 结构化原单证据。
        :param key: 可选幂等键；人工补录证据时提供，不触发终端资源拒单补查。
        :return: 更新后的原单。
        """
        inserted_scope: ScopeKey | None = None
        try:
            with self.uow.write() as tx:
                result, demand = self.execution.apply_order_evidence_in_tx(tx, order_id, evidence, key=key)
                if demand is not None:
                    inserted_scope = self.collection.block_rejected_resource_in_tx(tx, demand.plan)
        except DatabaseError as exc:
            with self.uow.read() as tx:
                recovered = self.execution.recover_committed_evidence_in_tx(tx, order_id, evidence)
                if recovered is not None:
                    return recovered
            raise Rejected(Problem("commit_unknown", "原单证据提交未确认，未盲目重复记账")) from exc
        if inserted_scope is not None:
            self.collection.mark_scope_retryable(inserted_scope)
        if demand is not None:
            self.collection.resolve_resource_rejection(demand.order_id, demand.plan)
        return result

    def observe_terminal(self, order_id: str, evidence: OrderEvidence) -> tuple[Order, bool]:
        """
        在短写事务内保存直接查询取得的终端观察及潜在拒单阻断，提交后在事务与锁外执行资源核对。

        :param order_id: 本地原单稳定身份。
        :param evidence: 结构化原单证据。
        :return: (更新后的原单, 本次观察是否与已核清事实矛盾)。
        """
        inserted_scope: ScopeKey | None = None
        with self.uow.write() as tx:
            observation = self.execution.observe_collection_in_tx(tx, order_id, evidence, None)
            if observation.rejection_demand is not None:
                inserted_scope = self.collection.block_rejected_resource_in_tx(tx, observation.rejection_demand.plan)
        if inserted_scope is not None:
            self.collection.mark_scope_retryable(inserted_scope)
        if observation.rejection_demand is not None:
            self.collection.resolve_resource_rejection(
                observation.rejection_demand.order_id,
                observation.rejection_demand.plan,
            )
        return observation.order, observation.conflict

    def query_order(self, order_id: str, key: str | None = None, *, deadline: datetime | None = None) -> Order:
        """
        在数据库事务之外查询单笔原单证据，通过外层编排落盘并在产生资源拒单时于锁外补查账户资源。

        :param order_id: 本地原单稳定身份。
        :param key: 可选人工查询幂等键。
        :param deadline: 可选查询截止时点。
        :return: 查询并应用证据后的原单。
        """
        end = deadline or self.clock.now() + timedelta(seconds=5)
        if key is not None:
            order, should_query = self.execution.begin_query_command(order_id, key)
            if not should_query:
                return order
            try:
                evidence = self.execution.fetch_query_evidence(order, end, manual=True)
                result, conflict = self.observe_terminal(order_id, evidence)
                if conflict:
                    raise Rejected(Problem("insufficient_evidence", "新证据与已核对结果冲突，请人工核对"))
                return result
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise
                self.execution.rollback_query_command(order_id, key)
                raise Rejected(replace(exc.problem, message=f"{exc.problem.message}；本次未更新原单")) from exc
        order = self.execution.get_order(order_id)
        evidence = self.execution.fetch_query_evidence(order, end, manual=False)
        return self.observe_terminal(order_id, evidence)[0]

    def cancel_order(self, order_id: str, key: str) -> Order:
        """
        申请撤单：短写事务先记请求，事务外调用终端，结果经外层编排落盘；未知结果不重发、不释放余量。

        :param order_id: 本地原单稳定身份。
        :param key: 撤单幂等键。
        :return: 更新后的原单。
        """
        order, now, should_send = self.execution.begin_cancel_order(order_id, key)
        if not should_send:
            return order
        try:
            evidence, denied = self.execution.send_cancel_order(order, now + timedelta(seconds=5))
            if evidence is None:
                return self.execution.record_cancel_failure(order_id, denied=denied)
            return self.reconcile_order(order_id, evidence)
        finally:
            self.execution.finish_order_action(order_id)

    def retry_authorized_plans(self) -> None:
        """
        先在锁外逐笔处理待补查的终端资源拒单，再在原期限内重试尚未发送的已授权固定计划。
        """
        waiting, rejections = self.execution.prepare_authorized_retries()
        for rejection in rejections:
            self.collection.resolve_resource_rejection(rejection.order_id, rejection.plan)
        for plan in waiting:
            try:
                self.confirm_plan(plan.plan_id)
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise

    def collect(self) -> tuple[Order, ...]:
        """
        执行一轮原单活动跟踪，释放采集锁后再处理外部成交、证据矛盾与资源拒单触发的完整核对需求。

        :return: 本轮更新的原单元组。
        """
        outcome = self.collection.collect_tracking()
        self.collection.handle_tracking_follow_up(outcome)
        return outcome.orders
