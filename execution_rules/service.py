"""
单账户执行服务。提交前写入稳定原单；只有确认提交成功的调用者可以跨终端发送点。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlite3 import Connection, DatabaseError
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import Problem, Rejected
from contracts.data import Quote, SecurityFacts
from contracts.execution import Batch, Order, OrderEvidence, Plan, PlanCancellation
from contracts.ledger import AccountSnapshot

from .evidence import apply_evidence, same_observation
from .planning import CANCELLED_REASON, EXPIRED_REASON, Planner
from .rules import BEIJING, cancellable, phase_end, price_at, sell_quantity
from .store import BATCHES, EVIDENCE, ORDERS, PLANS

PLAN_CANCELLATIONS = TypeAdapter(PlanCancellation)


class WorkbenchExecution(Planner):
    """
    同一实例处理账户内批次与原单；构造不探测终端。所有外部 I/O 在事务外。
    """

    collect_account: Callable[[], tuple[Order, ...]] | None = None
    account_submission_check: Callable[[Connection, Plan], None] | None = None

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]:
        """
        固定完整批次，只为首次生成且主节点为自动的计划尝试一次提交。
        """
        with self._turn(batch):
            if self.collect_account is not None:
                self.collect_account()
            plans, new = self._plan(batch)
            if new:
                for plan in plans:
                    if plan.status == "authorized":
                        try:
                            self.confirm_plan(plan.plan_id)
                        except Rejected as exc:
                            if exc.problem.code == "commit_unknown":
                                raise
                with self.uow.read() as tx:
                    return PLANS.select(tx, batch_id=batch.batch_id)
            return plans

    def expire_due_plans(self, now: datetime) -> None:
        """
        落盘所有达到截止时间的未发计划，不访问终端；没有到期项时不取得写锁。
        """
        with self.uow.read() as tx:
            due = any(
                plan.deadline <= now for status in ("pending", "authorized") for plan in PLANS.select(tx, status=status)
            )
        if due:
            with self.uow.write() as tx:
                self._expire(tx, now)

    def get_plan(self, plan_id: str) -> Plan:
        """
        取固定计划；已过期限的未发计划显示为失效。
        """
        with self.uow.read() as tx:
            p = PLANS.get(tx, plan_id)
        if p.status in ("pending", "authorized") and p.deadline <= self.clock.now():
            with self.uow.write() as tx:
                self._expire(tx, self.clock.now())
                return PLANS.get(tx, plan_id)
        return p

    def get_order(self, order_id: str) -> Order:
        """
        读取原单所有独立进度。
        """
        with self.uow.read() as tx:
            return ORDERS.get(tx, order_id)

    def origin(self, order_id: str) -> tuple[Plan, date]:
        """
        为 xiadan 精确核对返回原计划和交易日，不依赖适配器进程内映射。
        """
        with self.uow.read() as tx:
            order = ORDERS.get(tx, order_id)
            (day,) = tx.execute("SELECT day FROM ex_origin WHERE id=?", (order_id,)).fetchone()
            return PLANS.get(tx, order.plan_id), date.fromisoformat(day)

    def _require(
        self, tx: Connection, p: Plan, account: AccountSnapshot, data: tuple[Quote, SecurityFacts], now: datetime
    ) -> None:
        if tx.execute("SELECT 1 FROM ex_dispute WHERE unit_id=? LIMIT 1", (p.position.unit_id,)).fetchone():
            raise Rejected(Problem("blocked", "本单元有与已结账原单矛盾的券商证据，须核对资产"))
        if p.status not in ("pending", "authorized"):
            raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
        if now >= p.deadline:
            raise Rejected(Problem("expired", EXPIRED_REASON))
        batch = BATCHES.get(tx, p.batch_id)
        if self.account_submission_check is not None:
            self.account_submission_check(tx, p)
        self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now)
        if not 0 <= (now - account.received_at).total_seconds() <= 5:
            raise Rejected(Problem("expired", "账户证据已过期"))
        phase_end(now, p.rule)
        sec = p.position.security
        price, _ = price_at(sec, p.rule, *data, now)
        if price != p.limit_price:
            raise Rejected(Problem("blocked", "定价依据已变更，不能修改原计划限价"))
        # 现金、名额、归属、T+1、冻结及差异由同事务 Ledger.reserve 核验。
        # 只有零股申报例外依赖账户全部余额，是执行规则而非账本规则。
        if p.side == "sell":
            balance = next((h.shares for h in account.holdings if h.security == sec), 0)
            if not sell_quantity(p.shares, balance, sec):
                raise Rejected(Problem("blocked", "原计划卖量不再符合单笔申报规则"))

    def confirm_plan(self, plan_id: str) -> Order:
        """
        只确认固定计划，重复确认返回原单。提交异常重新读稳定身份，不在异常路径调用 send。
        """
        with self.uow.read() as tx:
            orders = ORDERS.select(tx, plan_id=plan_id)
            if orders:
                return orders[0]
            p = PLANS.get(tx, plan_id)
        waiting_for_account = False
        try:
            if p.status not in ("pending", "authorized"):
                raise Rejected(Problem("expired", p.reason or "固定计划已失效"))
            if self.clock.now() >= p.deadline:
                raise Rejected(Problem("expired", EXPIRED_REASON))
            data = self._market_inputs(p.position.security, p.deadline)
            waiting_for_account = True
            account = self.terminal.account(p.deadline)
            if p.side == "buy" and account.available_cash is None:
                raise Rejected(Problem("read_failed", "买入等待有效现金证据"))
            staged = False
            try:
                with self.uow.write() as tx:
                    orders = ORDERS.select(tx, plan_id=plan_id)
                    if orders:
                        return orders[0]
                    p = PLANS.get(tx, plan_id)
                    now = self.clock.now()
                    self._require(tx, p, account, data, now)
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
                    ORDERS.put(tx, order.order_id, order)
                    tx.execute(
                        "INSERT INTO ex_origin(id,day) VALUES (?,?)",
                        (order.order_id, now.astimezone(BEIJING).date().isoformat()),
                    )
                    self.ledger.reserve(tx, order.order_id, p, account)
                    waiting_for_account = False
                    PLANS.put(tx, p.plan_id, replace(p, status="submitted", reason=None))
                    staged = True
            except Exception as exc:
                if not staged and not isinstance(exc, DatabaseError):
                    raise
                with self.uow.read() as tx:
                    orders = ORDERS.select(tx, plan_id=plan_id)
                    if orders:
                        return orders[0]
                raise Rejected(Problem("commit_unknown", "发送前事务未确认，没有调用终端")) from exc
        except (Rejected, TimeoutError, OSError) as exc:
            error = exc if isinstance(exc, Rejected) else Rejected(Problem("read_failed", "发送前读取外部事实失败"))
            if error.problem.code != "commit_unknown":
                with self.uow.write() as tx:
                    orders = ORDERS.select(tx, plan_id=plan_id)
                    if orders:
                        return orders[0]
                    old = PLANS.get(tx, plan_id)
                    if old.status in ("pending", "authorized"):
                        now = self.clock.now()
                        if now >= old.deadline:
                            error = Rejected(Problem("expired", EXPIRED_REASON))
                        retry = waiting_for_account and error.problem.code in ("read_failed", "timeout", "busy")
                        if retry:
                            batch = BATCHES.get(tx, old.batch_id)
                            try:
                                self.gate.require_submission(tx, batch.workflow_id, batch.run_id, now)
                            except Rejected:
                                retry = False
                        if retry:
                            status, reason = "authorized", "等待有效账户证据"
                        else:
                            status, reason = "invalid", error.problem.message
                        PLANS.put(tx, plan_id, replace(old, status=status, reason=reason))
            if error is exc:
                raise
            raise error from exc
        try:
            evidence = self.terminal.send(order.order_id, p, p.deadline)
        # 第三方发送可能抛任意异常，原单已持久化，只查不重发。
        except Exception:  # noqa: BLE001
            return self.query_order(order.order_id)
        result = self.reconcile_order(order.order_id, evidence)
        return self.query_order(order.order_id) if result.reconciliation == "needs_evidence" else result

    def cancel_plan(self, plan_id: str, key: str) -> PlanCancellation:
        """
        在确认的同一事务边界内取消未发计划；已有原单时只指向原单，不撤销、不释放、不重发。
        """
        with self.uow.write() as tx:
            stored = tx.execute(
                "SELECT body FROM ex_command WHERE action='cancel_plan' AND target=? AND key=?",
                (plan_id, key),
            ).fetchone()
            if stored is not None:
                return PLAN_CANCELLATIONS.validate_json(stored[0])

            plan = PLANS.get(tx, plan_id)
            self._expire(tx, self.clock.now())
            plan = PLANS.get(tx, plan_id)
            orders = ORDERS.select(tx, plan_id=plan_id)
            if orders:
                result = PlanCancellation(
                    plan_id, "possibly_sent", orders[0].order_id, "原计划已生成原单，请按原单核对"
                )
            elif plan.status in ("pending", "authorized"):
                result = PlanCancellation(plan_id, "cancelled", None, CANCELLED_REASON)
                PLANS.put(tx, plan_id, replace(plan, status="invalid", reason=CANCELLED_REASON))
            else:
                result = PlanCancellation(plan_id, "already_cancelled", None, plan.reason or "固定计划已失效")
            tx.execute(
                "INSERT INTO ex_command VALUES ('cancel_plan',?,?,?)",
                (plan_id, key, PLAN_CANCELLATIONS.dump_json(result).decode()),
            )
            return result

    def _observe(self, order_id: str, evidence: OrderEvidence) -> Order:
        # 已结账的单元不能直接重扣。保存矛盾回报与单元门禁必须在同一事务。
        with self.uow.write() as tx:
            order = ORDERS.get(tx, order_id)
            parked = tx.execute(
                "SELECT body FROM ex_dispute WHERE order_id=? ORDER BY rowid DESC LIMIT 1", (order_id,)
            ).fetchone()
            if parked is None:
                tx.execute("SAVEPOINT terminal_observation")
                try:
                    return apply_evidence(
                        tx, self.ledger, order_id, evidence, self.clock.now(), None, refresh_observation=True
                    )
                except Rejected as exc:
                    if exc.problem.code != "invalid" or order.reconciliation != "reconciled":
                        raise
                    tx.execute("ROLLBACK TO terminal_observation")
                finally:
                    tx.execute("RELEASE terminal_observation")
            else:
                last = EVIDENCE.adapter.validate_json(parked[0])
                if same_observation(last, evidence):
                    if last.observed_at < evidence.observed_at <= self.clock.now():
                        refreshed = replace(last, observed_at=evidence.observed_at)
                        tx.execute(
                            "UPDATE ex_dispute SET body=? WHERE order_id=? AND body=?",
                            (EVIDENCE.adapter.dump_json(refreshed).decode(), order_id, parked[0]),
                        )
                    return order
            unit_id = PLANS.get(tx, order.plan_id).position.unit_id
            tx.execute(
                "INSERT OR IGNORE INTO ex_dispute VALUES (?,?,?)",
                (order_id, unit_id, EVIDENCE.adapter.dump_json(evidence).decode()),
            )
            order = replace(order, reconciliation="needs_evidence")
            ORDERS.put(tx, order_id, order)
            return order

    def reconcile_order(self, order_id: str, evidence: OrderEvidence, key: str | None = None) -> Order:
        """
        将结构化原单证据、成交、预占和账本变化作为单个事务提交。
        """
        try:
            with self.uow.write() as tx:
                if tx.execute("SELECT 1 FROM ex_dispute WHERE order_id=? LIMIT 1", (order_id,)).fetchone():
                    raise Rejected(Problem("blocked", "已结账原单存在矛盾证据，不能以普通补证重记已释放资产"))
                return apply_evidence(tx, self.ledger, order_id, evidence, self.clock.now(), key)
        except DatabaseError as exc:
            with self.uow.read() as tx:
                if EVIDENCE.find(tx, evidence.evidence_id) == evidence:
                    return ORDERS.get(tx, order_id)
            raise Rejected(Problem("commit_unknown", "原单证据提交未确认，未盲目重复记账")) from exc

    def query_order(self, order_id: str, key: str | None = None) -> Order:
        """
        按原单身份查询，期限独立于已失效的计划。查询失败不解除占用。
        """
        order = self.get_order(order_id)
        if key is not None:
            with self.uow.write() as tx:
                if not tx.execute(
                    "INSERT OR IGNORE INTO ex_command VALUES ('query',?,?, '')", (order_id, key)
                ).rowcount:
                    return ORDERS.get(tx, order_id)
        try:
            evidence = self.terminal.query(order, self.clock.now() + timedelta(seconds=5))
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
        return self._observe(order_id, evidence)

    def cancel_order(self, order_id: str, key: str) -> Order:
        """
        仅申请撤单；先记请求，再调用终端。撤单结果未知不重发、不释放。
        """
        now = self.clock.now()
        _, day = self.origin(order_id)
        open_day = self.market.trading_day(now.astimezone(BEIJING).date()) == "open"
        with self.uow.write() as tx:
            order = ORDERS.get(tx, order_id)
            if tx.execute(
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
            tx.execute("INSERT INTO ex_command VALUES ('cancel',?,?, '')", (order_id, key))
            order = replace(order, cancel_state="requested")
            ORDERS.put(tx, order_id, order)
        try:
            evidence = self.terminal.cancel(order, now + timedelta(seconds=5))
        # 明确拒绝的是本次撤单，不是原单。其他驱动错误不能证明撤单结果。
        except Exception as exc:  # noqa: BLE001
            denied = isinstance(exc, Rejected) and exc.problem.code in ("unsupported", "blocked")
            with self.uow.write() as tx:
                order = ORDERS.get(tx, order_id)
                if order.cancel_state == "requested":
                    order = replace(order, cancel_state="rejected" if denied else "unknown")
                    ORDERS.put(tx, order_id, order)
                return order
        return self.reconcile_order(order_id, evidence)

    def track_open(self) -> tuple[Order, ...]:
        """
        核对未决原单，并在原期限内重试已确认且尚未发送的计划。
        """
        if self.collect_account is not None:
            results = list(self.collect_account())
        else:
            with self.uow.read() as tx:
                pending = tuple(o.order_id for o in ORDERS.select(tx) if o.reconciliation != "reconciled")
            results = []
            for oid in pending:
                try:
                    results.append(self.query_order(oid))
                except Rejected:
                    results.append(self.get_order(oid))
        with self.uow.write() as tx:
            self._expire(tx, self.clock.now())
            waiting = PLANS.select(tx, status="authorized")
        for plan in waiting:
            try:
                self.confirm_plan(plan.plan_id)
            except Rejected as exc:
                if exc.problem.code == "commit_unknown":
                    raise
        return tuple(results)

    def recover(self) -> tuple[Order, ...]:
        """
        重启失效所有未发计划，保留既有原单和占用；只查原单，不补发旧命令。
        """
        with self.uow.write() as tx:
            for status in ("pending", "authorized"):
                for p in PLANS.select(tx, status=status):
                    PLANS.put(tx, p.plan_id, replace(p, status="invalid", reason="重启后原计划失效"))
            pending = any(o.reconciliation != "reconciled" for o in ORDERS.select(tx))
        if not pending:
            return ()
        return self.track_open()
