"""
统一全账户采集、原单核对、人工成交归属与连续历史覆盖。
"""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from sqlite3 import Connection
from threading import Lock
from typing import cast

from pydantic import TypeAdapter

from app.terminal_api.models import Exchange, ExternalOrderReference, FillEvidence
from app.terminal_api.models import Security as TerminalSecurity
from app.terminal_api.models import Side as TerminalSide
from app.terminal_api.plugin import (
    ActivityEvidence,
    CashTransferEvidence,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
)
from contracts.common import Problem, Rejected, Security
from contracts.execution import Order, Plan
from contracts.ledger import (
    AccountBaseline,
    AccountReconciliation,
    AccountSnapshot,
    ReconciliationCheck,
    ReconciliationChecks,
)
from portfolio.external import external_identity
from portfolio.ledger import WorkbenchLedger
from storage.account_state import resource_revision

from .rules import BEIJING
from .service import ScopedReadNeeded, WorkbenchExecution
from .store import ORDERS, PLANS
from .terminal import WorkbenchTerminal


class AccountDifference(Rejected):
    """
    核对得到的差异范围，须按实际差额资产阻断，不按本轮成交证券猜测。
    """

    def __init__(self, scopes: set[tuple[str, str, str]], reason: str, *, retryable: bool = False) -> None:
        super().__init__(Problem("blocked", reason))
        self.scopes = scopes
        self.retryable = retryable


_VERIFIED = ReconciliationCheck("verified", None)
_UNVERIFIED = ReconciliationCheck("unverified", "本轮未能核验")
_RETRY_DELAY = timedelta(seconds=5)
_TRACKING_INTERVAL = timedelta(seconds=2)
_MAX_TRACKING_BACKOFF = timedelta(seconds=16)
_SCOPED_READ_FAILURE = "按需读取失败："
_TRACKING_READ_FAILURE = "原单跟踪读取失败："
_ESCALATING = "发现账户变化，等待完整核对"


def _failed(reason: str) -> ReconciliationCheck:
    return ReconciliationCheck("failed", reason)


def _activity_sort_key(item: FillEvidence | CashTransferEvidence) -> tuple[datetime, str]:
    if isinstance(item, CashTransferEvidence):
        # 日精度只在已排除同日买入顺序歧义后排序，不用该排序值判断基准覆盖。
        at = item.occurred_at
        return (at if isinstance(at, datetime) else datetime.combine(at, time.min, BEIJING)), item.transfer_id
    return cast(datetime, item.occurred_at), external_identity(item)


def _transfer_after_baseline(transfer: CashTransferEvidence, baseline: datetime) -> bool:
    at = transfer.occurred_at
    # 基准日当天的日期凭证无法由时刻截断；去重后须结合实测资产核对决定能否提交。
    return at > baseline if isinstance(at, datetime) else at >= baseline.astimezone(BEIJING).date()


def _transfers_need_reconciliation(tx: Connection, transfers: tuple[CashTransferEvidence, ...]) -> bool:
    adapter = TypeAdapter(CashTransferEvidence)
    for transfer in transfers:
        row = tx.execute("SELECT evidence FROM wb_cash_transfer WHERE id=?", (transfer.transfer_id,)).fetchone()
        if row is None or adapter.validate_json(row[0]) != transfer:
            return True
    return False


@dataclass
class _FullRound:
    identity: ReconciliationCheck = _UNVERIFIED
    activity: ReconciliationCheck = _UNVERIFIED
    cash: ReconciliationCheck = _UNVERIFIED
    holdings: ReconciliationCheck = _UNVERIFIED
    freezes: ReconciliationCheck = _UNVERIFIED
    snapshot: AccountSnapshot | None = None
    transfers: tuple[CashTransferEvidence, ...] = ()
    needs_review: bool = False
    resource_basis_saved: bool = False
    activity_error: Rejected | None = None
    outside_scope: bool = False

    def save(self, tx: Connection, checked_at: datetime) -> AccountReconciliation:
        checks = ReconciliationChecks(self.identity, self.activity, self.cash, self.holdings, self.freezes)
        complete = all(
            check.state == "verified"
            for check in (self.identity, self.activity, self.cash, self.holdings, self.freezes)
        )
        row = tx.execute("SELECT covered FROM wb_collection WHERE id=1").fetchone()
        result = AccountReconciliation(
            complete, checked_at, date.fromisoformat(row[0]) if row and row[0] else None, checks, self.snapshot
        )
        tx.execute(
            "INSERT INTO wb_reconciliation VALUES(1,?) ON CONFLICT(id) DO UPDATE SET result=excluded.result",
            (TypeAdapter(AccountReconciliation).dump_json(result).decode(),),
        )
        return result


@dataclass
class _FullRequest:
    result: Future[AccountReconciliation]
    coverage: tuple[date, int] | None = None
    reuse: _ReusableActivity | None = None


@dataclass(frozen=True)
class _ReusableActivity:
    activity: ActivityEvidence
    started: datetime
    generation: int
    action_revision: int
    resource_revision: int


class _FullReadNeeded(Exception):
    def __init__(self, activity: _ReusableActivity | None = None) -> None:
        self.activity = activity


class AccountCollection:
    """
    同一账户一轮只读一次整表；失败不推进水位，不解除未知原单预占。
    """

    def __init__(self, execution: WorkbenchExecution, ledger: WorkbenchLedger, terminal: WorkbenchTerminal) -> None:
        self.execution, self.ledger, self.terminal = execution, ledger, terminal
        self.uow, self.clock = execution.uow, execution.clock
        self._lock = Lock()
        self._full_lock = Lock()
        self._full: list[_FullRequest] = []
        self._scoped: dict[tuple[date, int, ResourceScope], Future[None]] = {}
        self._generation = 0
        self._completed: tuple[date, int] | None = None
        self._resource_basis: tuple[date, int] | None = None
        self._retry_at: datetime | None = None
        self._needs_review: tuple[date, int] | None = None
        self._finished: datetime | None = None
        self._tracking_delay = _TRACKING_INTERVAL
        self._manual: tuple[FillEvidence, ...] = ()
        self._observed: datetime | None = None
        with self.uow.write() as tx:
            tx.execute("UPDATE wb_collection SET checked=NULL,reason='重启后等待连续补采和账户核对' WHERE id=1")

    def require_submission(self, tx: Connection, plan: Plan) -> None:
        """
        使用当前连接的同日核对基准与计划相关的阻断证据决定准入。
        """
        self._require_basis(tx, partial=True)
        blockers = tx.execute("SELECT scope,market,code,reason FROM wb_collection_blocker").fetchall()
        relevant = [
            reason
            for scope, market, code, reason in blockers
            if scope == "all"
            or (scope == "cash" and plan.side == "buy")
            or (scope == "holdings" and plan.side == "sell")
            or (scope == "security" and (market, code) == (plan.position.security.market, plan.position.security.code))
        ]
        if relevant:
            reason = "；".join(sorted(set(relevant)))
            if all(reason.startswith(_SCOPED_READ_FAILURE) for reason in relevant):
                raise ScopedReadNeeded(reason)
            raise Rejected(Problem("read_failed", reason))

    def require_allocation(self, tx: Connection, result: AccountReconciliation) -> None:
        """
        在归属写事务中检查该次完整核对仍是当前连接、当日保存的基准。
        """
        if not result.complete or result.snapshot is None:
            checks = result.checks
            reasons = dict.fromkeys(
                check.reason
                for check in (checks.identity, checks.activity, checks.cash, checks.holdings, checks.freezes)
                if check.state == "failed" and check.reason
            )
            reason = "；".join(reasons) or "等待当日完整账户核对"
            raise Rejected(Problem("read_failed", f"归属未确认：{reason}"))
        self._require_basis(tx)
        if not self.ledger.basis_matches(tx, result.snapshot.account_snapshot_id):
            raise Rejected(Problem("read_failed", "账户核对基准已更新，请重新核对后确认归属"))
        reasons = [row[0] for row in tx.execute("SELECT DISTINCT reason FROM wb_collection_blocker ORDER BY reason")]
        if reasons:
            raise Rejected(Problem("read_failed", f"归属未确认：{'；'.join(reasons)}"))

    def _require_basis(self, tx: Connection, *, partial: bool = False) -> None:
        with self._full_lock:
            now = self.clock.now()
            if partial and self._resource_basis == (now.astimezone(BEIJING).date(), self._generation):
                return
            reason = self._basis_wait_reason(now)
        if reason:
            row = tx.execute("SELECT reason FROM wb_collection WHERE id=1").fetchone()
            raise Rejected(Problem("read_failed", row[0] if row and row[0] else reason))

    def basis_wait_reason(self, now: datetime) -> str | None:
        """
        返回当前连接仍需完整核对的原因，供工作台状态显示。
        """
        with self._full_lock:
            return self._basis_wait_reason(now)

    def _basis_wait_reason(self, now: datetime) -> str | None:
        if self._completed == (now.astimezone(BEIJING).date(), self._generation):
            return None
        if self._generation and (self._completed is None or self._completed[1] != self._generation):
            return "重连后等待完整账户核对"
        return "等待当日完整账户核对"

    def reconnect(self) -> AccountReconciliation:
        """
        重连立即完整核对，旧连接上已经开始的采集不能满足新连接。
        """
        result = self._reconcile(reconnect=True)
        assert result is not None
        return result

    def lifecycle_due(self, now: datetime) -> bool:
        """
        判断启动或交易日 09:00 的完整核对是否需要唤醒后台任务。
        """
        with self._full_lock:
            coverage = (now.astimezone(BEIJING).date(), self._generation)
            return self._lifecycle_due(now) and not any(r.coverage in (None, coverage) for r in self._full)

    def run_lifecycle(self, now: datetime) -> AccountReconciliation | None:
        """
        执行当前到期的生命周期核对，并复用同日、同连接的在途核对。
        """
        return self._reconcile(automatic_at=now)

    def _lifecycle_due(self, now: datetime) -> bool:
        at = now.astimezone(BEIJING)
        day = at.date()
        if self._completed == (day, self._generation) or (self._retry_at and now < self._retry_at):
            return False
        if self._needs_review == (day, self._generation):
            return False
        return (
            self._completed is None
            or self._completed[1] != self._generation
            or (at.time() >= time(9) and self.execution.market.trading_day(day) == "open")
        )

    def reconcile(self) -> AccountReconciliation:
        """
        立即完成活动、成交归属和资产核对；同时在途的完整核对共用同一次实测。
        """
        result = self._reconcile()
        assert result is not None
        return result

    def _reconcile(
        self,
        *,
        reconnect: bool = False,
        automatic_at: datetime | None = None,
        deadline: datetime | None = None,
        reuse: _ReusableActivity | None = None,
    ) -> AccountReconciliation | None:
        if reconnect:
            # 与提交及归属写事务串行，重连请求登记后旧基准立即失去准入资格。
            with self.uow.write(), self._full_lock:
                self._generation += 1
                self._retry_at = None
        with self._full_lock:
            if automatic_at is not None and not self._lifecycle_due(automatic_at):
                return None
            coverage = (self.clock.now().astimezone(BEIJING).date(), self._generation)
            pending = next((r for r in self._full if r.coverage in (None, coverage)), None)
            leader = pending is None
            if pending is None:
                pending = _FullRequest(Future(), reuse=reuse)
                self._full.append(pending)
        if not leader:
            timeout = None if deadline is None else max(0, (deadline - self.clock.now()).total_seconds())
            try:
                return pending.result.result(timeout=timeout)
            except TimeoutError as exc:
                raise Rejected(Problem("timeout", "固定计划期限内未等到完整账户核对")) from exc
        budget = None if deadline is None else max(0, (deadline - self.clock.now()).total_seconds())
        acquired = self._lock.acquire() if budget is None else self._lock.acquire(timeout=budget)
        if not acquired:
            error = Rejected(Problem("timeout", "固定计划期限内未取得完整核对槽"))
            with self._full_lock:
                self._full.remove(pending)
                pending.result.set_exception(error)
            raise error
        try:
            with self._full_lock:
                day = self.clock.now().astimezone(BEIJING).date()
                generation = self._generation
                pending.coverage = day, generation
                reuse = pending.reuse
            full = _FullRound()
            try:
                _, result = self._run(full=full, deadline=deadline, reuse=reuse)
            except Exception as exc:
                with self._full_lock:
                    self._full.remove(pending)
                    pending.result.set_exception(exc)
                raise
            assert result is not None
            if self._observed is not None:
                self._finished = self.clock.now()
                self._tracking_delay = _TRACKING_INTERVAL
            with self._full_lock:
                self._full.remove(pending)
                if generation == self._generation:
                    completed_day = result.checked_at.astimezone(BEIJING).date()
                    if full.resource_basis_saved and completed_day == day:
                        self._resource_basis = day, generation
                    if result.complete and result.covered_through == completed_day:
                        self._completed = completed_day, generation
                        self._retry_at = self._needs_review = None
                    elif full.needs_review:
                        self._needs_review = day, generation
                    else:
                        self._needs_review = None
                        self._retry_at = self.clock.now() + _RETRY_DELAY
                pending.result.set_result(result)
            return result
        finally:
            self._lock.release()

    def check_resources(self, plan: Plan, deadline: datetime) -> None:
        """
        在计划原期限内核对现金或目标证券。发现外部变化或矛盾时改用完整核对。
        """
        security = None if plan.side == "buy" else plan.position.security
        scope: ResourceScope = (
            "cash" if security is None else TerminalSecurity(Exchange(security.market), security.code)
        )
        with self._full_lock:
            day, generation = self.clock.now().astimezone(BEIJING).date(), self._generation
            coverage = day, generation
            full = next((request for request in self._full if request.coverage in (None, coverage)), None)
            request_key = day, generation, scope
            request = self._scoped.get(request_key)
            leader = request is None and full is None
            if leader:
                request = self._scoped[request_key] = Future()
        if not leader:
            try:
                budget = max(0, (deadline - self.clock.now()).total_seconds())
                if full is not None:
                    full.result.result(timeout=budget)
                else:
                    assert request is not None
                    request.result(timeout=budget)
            except TimeoutError as exc:
                raise Rejected(Problem("timeout", "固定计划期限内未等到所需账户证据")) from exc
            if full is not None:
                with self.uow.read() as tx:
                    self.require_submission(tx, plan)
            return
        assert request is not None
        try:
            self._check_resources(plan, deadline, scope, security, generation)
        except Exception as exc:
            request.set_exception(exc)
            raise
        else:
            request.set_result(None)
        finally:
            with self._full_lock:
                del self._scoped[request_key]

    def _check_resources(
        self, plan: Plan, deadline: datetime, scope: ResourceScope, security: Security | None, generation: int
    ) -> None:
        budget = max(0, (deadline - self.clock.now()).total_seconds())
        if not self._lock.acquire(timeout=budget):
            raise Rejected(Problem("timeout", "固定计划期限内未取得账户核对槽"))
        key = ("cash", "", "") if security is None else ("security", security.market, security.code)
        run_full = False
        reuse = None
        try:
            if self.clock.now() >= deadline:
                raise Rejected(Problem("timeout", "固定计划的账户补查期限已到"))
            self._reset_round()
            try:
                self._collect(full=None, deadline=deadline, scope=scope, security=security, generation=generation)
            except _FullReadNeeded as exc:
                # 测到的差异须完整核对；等待期间先限制新单，避免其他计划使用已知存疑的证据。
                self._block(("all", "", ""), _ESCALATING)
                run_full = True
                reuse = exc.activity
                self._offer_activity(reuse)
            except Rejected as exc:
                if exc.problem.code in ("read_failed", "timeout"):
                    self._block(
                        ("all", "", "") if self._observed is None else key,
                        f"{_SCOPED_READ_FAILURE}{exc.problem.message}",
                    )
                elif exc.problem.code in ("blocked", "insufficient_evidence"):
                    self._block(("all", "", ""), exc.problem.message)
                    raise Rejected(Problem("read_failed", exc.problem.message)) from exc
                raise
            finally:
                if self._observed is not None:
                    self._finished = self.clock.now()
                    self._tracking_delay = _TRACKING_INTERVAL
        finally:
            self._lock.release()
        if run_full:
            result = self._reconcile(deadline=deadline, reuse=reuse)
            assert result is not None
            if self._generation != generation:
                raise Rejected(Problem("busy", "补查期间已重连，等待当前账户核对"))
            checks = result.checks
            if not result.complete:
                reason = next((c.reason for c in (checks.identity, checks.activity, checks.freezes) if c.reason), None)
                if reason and self.clock.now() >= deadline:
                    raise Rejected(Problem("timeout", reason))
                with self.uow.read() as tx:
                    self.require_submission(tx, plan)

    def _block(self, scope: tuple[str, str, str], reason: str) -> None:
        with self.uow.write() as tx:
            tx.execute("INSERT OR REPLACE INTO wb_collection_blocker VALUES(?,?,?,?)", (*scope, reason))

    def _offer_activity(self, reuse: _ReusableActivity | None) -> None:
        if reuse is not None:
            with self._full_lock:
                for request in self._full:
                    if request.coverage is None:
                        request.reuse = reuse

    def identity_failed(self) -> None:
        """
        原生操作点核验到错误的账户身份时，阻止新委托直到重新核对。
        """
        self._block(("all", "", ""), "终端原账户或日期核验失败，等待完整账户核对")

    def block_rejected_resource(self, tx: Connection, plan: Plan) -> None:
        """
        在拒单落盘事务内限制相应资源，保留同范围原有的核对阻断。
        """
        security = plan.position.security
        scope = ("cash", "", "") if plan.side == "buy" else ("security", security.market, security.code)
        tx.execute(
            "INSERT OR IGNORE INTO wb_collection_blocker VALUES(?,?,?,?)",
            (*scope, "终端资源不足拒单，等待相关资源核对"),
        )

    def status_evidence(self) -> tuple[datetime | None, str | None]:
        """
        返回保存的活动核对时间和当前限制原因，供宿主展示。
        """
        with self.uow.read() as tx:
            row = tx.execute("SELECT checked,reason FROM wb_collection WHERE id=1").fetchone()
            blockers = [r[0] for r in tx.execute("SELECT DISTINCT reason FROM wb_collection_blocker ORDER BY reason")]
        checked_at = datetime.fromisoformat(row[0]) if row and row[0] else None
        return checked_at, (row[1] if row else None) or "；".join(blockers) or self.basis_wait_reason(self.clock.now())

    def tracking_due(self, now: datetime) -> bool:
        """
        判断账户是否有到期的原单跟踪需求；在途核对结束后再安排下一轮。
        """
        if self._lock.locked():
            return False
        return self._tracking_due(now)

    def _tracking_due(self, now: datetime) -> bool:
        return (self._finished is None or now >= self._finished + self._tracking_delay) and self.execution.tracking_due(
            now, _TRACKING_INTERVAL
        )

    def collect(self) -> tuple[Order, ...]:
        """
        合并到期原单的账户活动需求，重叠补采实际遗漏日期。
        """
        if not self._lock.acquire(blocking=False):
            return ()
        try:
            if not self._tracking_due(self.clock.now()):
                return ()
            try:
                return self._run()[0]
            finally:
                self._finished = self.clock.now()
                self._tracking_delay = (
                    min(self._tracking_delay * 2, _MAX_TRACKING_BACKOFF)
                    if self._observed is None
                    else _TRACKING_INTERVAL
                )
        finally:
            self._lock.release()

    def _run(
        self,
        *,
        full: _FullRound | None = None,
        deadline: datetime | None = None,
        reuse: _ReusableActivity | None = None,
    ) -> tuple[tuple[Order, ...], AccountReconciliation | None]:
        self._reset_round()
        try:
            return self._collect(full=full, deadline=deadline, reuse=reuse)
        except Exception as exc:  # noqa: BLE001 — 采集失败留水位，公开脱敏原因并等待下一轮。
            reason = exc.problem.message if isinstance(exc, Rejected) else "账户活动采集失败或历史能力不可用，等待核对"
            tracking_read_failed = (
                full is None
                and self._observed is None
                and (not isinstance(exc, Rejected) or exc.problem.code != "blocked")
            )
            with self.uow.write() as tx:
                if (
                    full is not None
                    and not full.activity.reason
                    and isinstance(exc, Rejected)
                    and exc.problem.code in ("read_failed", "timeout", "busy")
                ):
                    full.activity = _failed(reason)
                tx.execute(
                    "INSERT INTO wb_collection(id,reason) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET reason=excluded.reason",
                    (reason,),
                )
                scopes = (
                    {
                        ("cash", "", ""),
                        *(("security", f.security.exchange.value, f.security.code) for f in self._manual),
                    }
                    if self._manual
                    else {("all", "", "")}
                )
                if isinstance(exc, AccountDifference):
                    scopes = exc.scopes | (scopes if self._manual else set())
                # 并发事务导致本轮无法建立新基准，旧基准仍可叠加已确认的变化。
                if tracking_read_failed:
                    tx.execute(
                        "INSERT OR IGNORE INTO wb_collection_blocker VALUES('all','','',?)",
                        (f"{_TRACKING_READ_FAILURE}{reason}",),
                    )
                elif not isinstance(exc, Rejected) or exc.problem.code != "busy":
                    tx.execute("DELETE FROM wb_collection_blocker WHERE scope='all' AND reason=?", (_ESCALATING,))
                    # 持仓差异回滚账本事务；已经对齐的独立现金证据仍可解除之前的现金阻断。
                    if (
                        isinstance(exc, AccountDifference)
                        and full is not None
                        and full.cash.state == "verified"
                        and ("cash", "", "") not in scopes
                    ):
                        tx.execute("DELETE FROM wb_collection_blocker WHERE scope='cash'")
                    tx.executemany(
                        "INSERT OR REPLACE INTO wb_collection_blocker VALUES(?,?,?,?)",
                        ((*scope, reason) for scope in scopes),
                    )
                if full is not None:
                    full.needs_review = (
                        self.terminal.session is None
                        or (isinstance(exc, AccountDifference) and not exc.retryable)
                        or (isinstance(exc, Rejected) and exc.problem.code in ("insufficient_evidence", "unsupported"))
                    )
                    if all(
                        check.state == "verified"
                        for check in (full.identity, full.activity, full.cash, full.holdings, full.freezes)
                    ):
                        full.activity = _failed(reason)
                    return (), full.save(tx, self.clock.now())
                if self._observed is not None:
                    tx.execute("UPDATE wb_collection SET checked=? WHERE id=1", (self._observed.isoformat(),))
            return (), None

    def _reset_round(self) -> None:
        self._manual = ()
        self._observed = None

    def _collect(
        self,
        *,
        full: _FullRound | None,
        deadline: datetime | None = None,
        scope: ResourceScope | None = None,
        security: Security | None = None,
        generation: int | None = None,
        reuse: _ReusableActivity | None = None,
    ) -> tuple[tuple[Order, ...], AccountReconciliation | None]:
        started = self.clock.now()
        action_revision = self.execution.action_revision()
        today = started.astimezone(BEIJING).date()
        generation = self._generation if generation is None else generation
        with self.uow.read() as tx:
            row = tx.execute("SELECT baseline,covered FROM wb_collection WHERE id=1").fetchone()
            local = ORDERS.select(tx)
            origins = {oid: date.fromisoformat(day) for oid, day in tx.execute("SELECT id,day FROM ex_origin")}
        baseline = datetime.fromisoformat(row[0]) if row and row[0] else None
        start = date.fromisoformat(row[1]) if row and row[1] else today
        unresolved = tuple(o for o in local if o.reconciliation != "reconciled")
        if unresolved:
            start = min(start, *(origins[o.order_id] for o in unresolved))
        # 缺合同号只读原请求的迟到发送回报；不触发逐单整表采集。
        for order in unresolved:
            if order.external_order_id is None and self.execution.activity_covers(order.order_id, started):
                self.execution.query_order(order.order_id, deadline=deadline)
        if deadline is None:
            # 补采覆盖首尾月份，给每月历史四秒、当日与资产八秒；固定计划的原期限绝不延长。
            months = (today.year - start.year) * 12 + today.month - start.month + 1
            deadline = started + timedelta(seconds=min(120, months * 4 + 8))
        tracked = {o.order_id for o in local if self.execution.activity_covers(o.order_id, started)}
        account = None
        revision_before_capture = None
        evidence = full or _FullRound()
        if full is not None or scope is not None:
            with self.uow.read() as tx:
                revision_before_capture = resource_revision(tx)
            if reuse is not None and (
                reuse.generation != generation
                or reuse.action_revision != action_revision
                or reuse.resource_revision != revision_before_capture
                or (reuse.activity.start_date, reuse.activity.end_date) != (start, today)
                or started - reuse.activity.observed_at > _RETRY_DELAY
            ):
                reuse = None
            if reuse is not None:
                started = reuse.started
            activity, account = self._measure(
                evidence,
                start,
                today,
                deadline,
                revision_before_capture,
                scope=scope,
                activity=reuse.activity if reuse is not None else None,
            )
        else:
            activity = self.terminal.activity(start, today, deadline)
            self._validate_activity(evidence, activity, start, today)
        activity_error = evidence.activity_error
        if activity_error is not None:
            if activity.current is None or start == today:
                raise activity_error
            activity = self.terminal.activity_evidence(activity.current, today, today)
        self._observed = activity.observed_at
        external_orders = {o.reference: o for o in activity.orders}
        with self.uow.read() as tx:
            known = self._known(tx, activity.account_id)
        results = []
        contradicted = False
        for reference, order in known.items():
            if activity_error is not None and reference.order_date != today:
                continue
            if order.order_id not in tracked or not self.execution.activity_covers(order.order_id, started):
                continue
            if order.reconciliation != "reconciled" or reference in external_orders:
                order_evidence = QueryEvidence(
                    external_orders.get(reference), tuple(f for f in activity.fills if f.reference == reference)
                )
                observed, conflict, revision_before_capture = self.execution.observe_collection(
                    order.order_id,
                    self.terminal.order_evidence(order, order_evidence),
                    revision_before_capture,
                    activity_started=started,
                )
                results.append(observed)
                contradicted = contradicted or conflict
        if activity_error is not None:
            raise activity_error
        # 本地原单先记账；人工归属在独立的同一事务中失败可回滚整个批次。
        with self.uow.read() as tx:
            remaining = tuple(o for o in ORDERS.select(tx) if o.reconciliation == "needs_evidence")
            # 只用于决定本轮是否读取账户和失败时的阻断范围；人工成交的归类与去重以写事务为准。
            unseen = tuple(
                f
                for f in activity.fills
                if f.reference not in known
                and not tx.execute("SELECT 1 FROM wb_activity_seen WHERE id=?", (external_identity(f),)).fetchone()
            )
            changed_transfers = scope is not None and _transfers_need_reconciliation(tx, evidence.transfers)
            revision = resource_revision(tx)
            if revision_before_capture is not None and revision_before_capture != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
        # 结果未知的原单可随现有基准继续预占。已获受理但累计明细未齐时不能把差额纳入新基准。
        if (
            remaining
            and scope is None
            and (
                baseline is None
                or ((full is not None or unseen or contradicted) and any(o.acceptance == "accepted" for o in remaining))
            )
        ):
            raise Rejected(Problem("read_failed", "原单累计与逐笔尚未核清，等待有效证据"))
        self._manual = unseen
        reusable = _ReusableActivity(activity, started, generation, action_revision, revision)
        if scope is not None and (unseen or contradicted or evidence.outside_scope or changed_transfers):
            raise _FullReadNeeded(reusable)
        if scope is not None and remaining:
            with self.uow.read() as tx:
                if any(
                    order.acceptance == "accepted"
                    and (security is None or PLANS.get(tx, order.plan_id).position.security == security)
                    for order in remaining
                ):
                    raise Rejected(Problem("read_failed", "原单累计与逐笔尚未核清，等待有效证据"))
        # 已核清原单出现矛盾成交时不入账，须读取账户由资产核对按证券和现金阻断真实偏差。
        needs_account = baseline is None or bool(unseen) or contradicted
        supplemented = needs_account and full is None and scope is None
        if supplemented:
            if unseen and any(o.external_order_id is None for o in remaining):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            if action_revision != self.execution.action_revision():
                raise Rejected(Problem("busy", "采集期间有发撤动作，等待重新核对"))
            full = _FullRound()
            _, account = self._measure(full, start, today, deadline, revision, activity=activity)
        if full is not None and account is None:
            raise Rejected(Problem("read_failed", "未取得资产核对证据"))
        adapter = TypeAdapter(FillEvidence)
        with self.uow.write() as tx:
            if generation != self._generation:
                raise Rejected(Problem("busy", "补查期间已重连，等待当前账户核对"))
            if resource_revision(tx) != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
            if (supplemented or reuse is not None) and action_revision != self.execution.action_revision():
                raise Rejected(Problem("busy", "采集期间有发撤动作，等待重新核对"))
            current = ORDERS.select(tx)
            if (full is not None or scope is not None) and {o.order_id for o in current} != {o.order_id for o in local}:
                raise Rejected(Problem("busy", "采集期间新增本地原单，等待重新核对"))
            known = self._known(tx, activity.account_id)
            manual = [f for f in activity.fills if f.reference not in known]
            fresh = []
            for fill in manual:
                seen = tx.execute(
                    "SELECT evidence FROM wb_activity_seen WHERE id=?", (external_identity(fill),)
                ).fetchone()
                if seen is None:
                    fresh.append(fill)
                elif adapter.validate_json(seen[0]) != fill:
                    if scope is not None:
                        raise _FullReadNeeded(reusable)
                    raise Rejected(Problem("insufficient_evidence", "历史成交身份出现矛盾事实"))
            if scope is not None:
                if fresh:
                    raise _FullReadNeeded(reusable)
                if account is None or (scope == "cash" and account.available_cash is None):
                    raise Rejected(Problem("read_failed", "计划所需的资产或冻结证据读取失败"))
                if not self.ledger.save_resource_basis(tx, account, security):
                    raise _FullReadNeeded(reusable)
                key = ("cash", "", "") if security is None else ("security", security.market, security.code)
                tx.execute("DELETE FROM wb_collection_blocker WHERE scope=? AND market=? AND code=?", key)
                tx.execute(
                    "DELETE FROM wb_collection_blocker WHERE scope='all' AND reason LIKE ?",
                    (f"{_SCOPED_READ_FAILURE}%",),
                )
            if fresh and any(
                o.external_order_id is None and o.send_state != "not_sent" and o.reconciliation != "reconciled"
                for o in current
            ):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            transfers = ()
            if full is not None:
                try:
                    transfers = self.ledger.unseen_transfers(tx, full.transfers)
                except Rejected as exc:
                    full.cash = _failed(exc.problem.message)
                    raise AccountDifference({("cash", "", "")}, exc.problem.message) from exc
                if account is None or full.freezes != _VERIFIED:
                    raise AccountDifference({("all", "", "")}, full.freezes.reason or "冻结证据不可用", retryable=True)
                if baseline is None:
                    self._require_asset_reads(full)
                elif fresh or transfers:
                    self._require_asset_reads(full, tx=tx, account=account)
            if baseline is None:
                if any(o.reconciliation != "reconciled" for o in current):
                    raise Rejected(Problem("blocked", "首次基准须先核清所有未决原单"))
                if account is None:
                    raise Rejected(Problem("read_failed", "基准缺少账户证据"))
                self.ledger.establish_external_baseline(tx, account)
                self.ledger.establish_external_fees(tx, tuple(manual))
                baseline = activity.observed_at
            else:
                if fresh and account is None:
                    raise Rejected(Problem("busy", "人工成交归类期间活动变化，等待重新核对"))
                date_transfers = {
                    transfer.occurred_at
                    for transfer in transfers
                    if not isinstance(transfer.occurred_at, datetime) and _transfer_after_baseline(transfer, baseline)
                }
                # 已登记的日精度流水只证明在成功核对时已存在；迟到的更早买入仍不能猜顺序。
                saved_days: set[date] = set()
                known_through = baseline
                if any(fill.side == TerminalSide.BUY for fill in fresh):
                    transfer_adapter = TypeAdapter(CashTransferEvidence)
                    saved_transfers = (
                        transfer_adapter.validate_json(row[0])
                        for row in tx.execute("SELECT evidence FROM wb_cash_transfer")
                    )
                    saved_days = {t.occurred_at for t in saved_transfers if not isinstance(t.occurred_at, datetime)}
                    saved_basis = tx.execute("SELECT body FROM wb_account_baseline WHERE id=1").fetchone()
                    if saved_basis:
                        known_through = TypeAdapter(AccountBaseline).validate_json(saved_basis[0]).checked_at
                ambiguous_buys = [
                    fill
                    for fill in manual
                    if fill.side == TerminalSide.BUY
                    and cast(datetime, fill.occurred_at) > baseline
                    and (
                        fill.fill_date in date_transfers
                        or (
                            fill in fresh
                            and fill.fill_date in saved_days
                            and cast(datetime, fill.occurred_at) <= known_through
                        )
                    )
                ]
                if ambiguous_buys:
                    reason = "日精度转入与同日人工买入先后不明，须核对资金归属"
                    assert full is not None
                    full.cash = _failed(reason)
                    raise AccountDifference(
                        {
                            ("cash", "", ""),
                            *(("security", f.security.exchange.value, f.security.code) for f in ambiguous_buys),
                        },
                        reason,
                    )
                # 按实际发生时间依次分摊；转入资金只能用于其后的人工买入。
                for item in sorted([*fresh, *transfers], key=_activity_sort_key):
                    occurred_at, _ = _activity_sort_key(item)
                    if isinstance(item, CashTransferEvidence):
                        if _transfer_after_baseline(item, baseline):
                            self.ledger.credit_transfer(tx, item.amount)
                    elif occurred_at <= baseline:
                        raise AccountDifference(
                            {("cash", "", ""), ("security", item.security.exchange.value, item.security.code)},
                            "出现基准覆盖中未记录的旧成交，须核对基准完整性",
                        )
                    else:
                        self.ledger.apply_external_fill(tx, item)
            blockers = {}
            if full is not None and account is not None and baseline is not None:
                blockers = self._asset_blockers(tx, full, account)
                if blockers and (fresh or transfers or contradicted):
                    if contradicted:
                        blockers.setdefault(("cash", "", ""), "账户活动与已核清原单矛盾")
                    raise AccountDifference(set(blockers), "；".join(dict.fromkeys(blockers.values())))
            if full is not None and contradicted:
                raise Rejected(Problem("insufficient_evidence", "账户活动与已核清原单矛盾"))
            checked_at = self.clock.now()
            if full is not None and account is not None:
                full.snapshot = replace(account, resource_revision=resource_revision(tx))
                holdings_observed = ("holdings", "", "") not in blockers
                if blockers:
                    self.ledger.save_partial_resource_basis(
                        tx, full.snapshot, cash_verified=full.cash == _VERIFIED, holdings_observed=holdings_observed
                    )
                    full.resource_basis_saved = holdings_observed or full.cash == _VERIFIED
                else:
                    self.ledger.save_reconciled_account(tx, full.snapshot)
                    self.ledger.save_account_baseline(
                        tx,
                        AccountBaseline(
                            full.snapshot.account_snapshot_id,
                            full.snapshot.received_at,
                            checked_at,
                            activity.observed_at,
                            start,
                            today,
                            full.snapshot.resource_revision,
                        ),
                    )
                    full.resource_basis_saved = True
            for fill in activity.fills:
                tx.execute(
                    "INSERT OR IGNORE INTO wb_activity_seen VALUES(?,?)",
                    (external_identity(fill), adapter.dump_json(fill).decode()),
                )
            if (full is not None and not blockers) or (full is None and self._completed == (today, generation)):
                tx.execute(
                    "INSERT INTO wb_collection VALUES(1,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET baseline=excluded.baseline,covered=excluded.covered,checked=excluded.checked,reason=NULL",
                    (baseline.isoformat(), today.isoformat(), checked_at.isoformat()),
                )
            else:
                # 启动、重连或日切未完成时仍可核对原单；下一次完整核对须保留原覆盖区间。
                tx.execute("UPDATE wb_collection SET checked=? WHERE id=1", (checked_at.isoformat(),))
            if full is not None:
                tx.execute("DELETE FROM wb_collection_blocker")
                tx.executemany(
                    "INSERT INTO wb_collection_blocker VALUES(?,?,?,?)",
                    ((*key, reason) for key, reason in blockers.items()),
                )
                if blockers:
                    tx.execute(
                        "UPDATE wb_collection SET reason=? WHERE id=1", ("；".join(dict.fromkeys(blockers.values())),)
                    )
            elif scope is None:
                tx.execute(
                    "DELETE FROM wb_collection_blocker WHERE scope='all' AND reason LIKE ?",
                    (f"{_TRACKING_READ_FAILURE}%",),
                )
            result = full.save(tx, checked_at) if full is not None else None
        if scope is not None:
            self._offer_activity(reusable)
        return tuple(results), result

    def _measure(
        self,
        full: _FullRound,
        start: date,
        end: date,
        deadline: datetime,
        revision: int,
        *,
        scope: ResourceScope | None = None,
        activity: ActivityEvidence | None = None,
    ) -> tuple[ActivityEvidence, AccountSnapshot | None]:
        try:
            evidence = self.terminal.reconciliation(start, end, deadline, scope=scope, activity=activity)
        except Rejected as exc:
            if exc.problem.code == "blocked":
                full.identity = _failed(exc.problem.message)
            else:
                full.activity = _failed(exc.problem.message)
            raise
        if activity is not None and evidence.activity != activity:
            raise Rejected(Problem("insufficient_evidence", "补读资产时活动证据发生变化"))
        activity_failure = self._sanitize_error(evidence.activity_error, evidence)
        self._validate_activity(full, evidence.activity, start, end, read_error=activity_failure)
        activity_error = full.activity_error
        if evidence.cash_transfer_error and evidence.account is not None:
            evidence = replace(evidence, account=replace(evidence.account, available_cash=None, frozen_cash=None))
        if evidence.account is None:
            full.cash = full.holdings = full.freezes = _failed("未取得资产核对证据")
        else:
            try:
                full.snapshot = self.terminal.account_evidence(evidence.account, revision)
            except Rejected as exc:
                if exc.problem.code == "blocked":
                    full.identity = _failed(exc.problem.message)
                    raise
                full.outside_scope = scope is not None
                full.cash = full.holdings = full.freezes = _failed(exc.problem.message)
            else:
                full.identity = _VERIFIED
                full.cash = _VERIFIED if evidence.account.available_cash is not None else _failed("现金证据不可用")
                full.holdings = _VERIFIED if evidence.account.positions is not None else _failed("持仓证据不可用")
                full.freezes = _VERIFIED if evidence.account.freezes is not None else _failed("冻结证据不可用")
                full.outside_scope = scope is not None and (
                    (
                        scope == "cash"
                        and (
                            evidence.account.positions is not None
                            or any(f.order.side.value != "buy" for f in evidence.account.freezes or ())
                        )
                    )
                    or (
                        isinstance(scope, TerminalSecurity)
                        and (
                            evidence.account.available_cash is not None
                            or any(h.security != scope for h in evidence.account.positions or ())
                            or any(
                                f.order.security != scope or f.order.side.value != "sell"
                                for f in evidence.account.freezes or ()
                            )
                        )
                    )
                )
        if evidence.cash_transfer_error:
            # 插件契约要求返回脱敏业务原因；额外遮蔽已绑定账户，避免错误回显账户标识。
            reason = self._sanitize_error(evidence.cash_transfer_error, evidence)
            assert reason is not None
            full.cash = _failed(reason)
        if evidence.activity is None and activity_error is not None:
            raise activity_error
        assert evidence.activity is not None
        if activity_error is not None:
            return evidence.activity, full.snapshot
        for transfer in evidence.cash_transfers:
            at = transfer.occurred_at
            if isinstance(at, datetime):
                valid_time = (
                    at.utcoffset() is not None
                    and start <= at.astimezone(BEIJING).date() <= end
                    and at <= self.clock.now()
                )
            else:
                valid_time = isinstance(at, date) and start <= at <= end
            if (
                transfer.account_id != evidence.activity.account_id
                or not transfer.transfer_id
                or not valid_time
                or not transfer.amount.is_finite()
                or transfer.amount <= 0
                or transfer.amount % Decimal("0.01")
            ):
                full.cash = _failed("现金转入证据无效或超出核对范围")
                raise AccountDifference({("cash", "", "")}, full.cash.reason or "现金转入证据无效")
        full.transfers = evidence.cash_transfers
        if scope is not None and (
            full.freezes.state != "verified" or (full.cash if scope == "cash" else full.holdings).state != "verified"
        ):
            return evidence.activity, None
        return evidence.activity, full.snapshot

    def _sanitize_error(self, reason: str | None, evidence: ReconciliationEvidence) -> str | None:
        if not reason:
            return None
        account_ids = {
            *(
                account.account_id
                for account in (evidence.activity, evidence.account)
                if account is not None and account.account_id
            ),
            *(
                (self.terminal.session.account_id,)
                if self.terminal.session is not None and self.terminal.session.account_id
                else ()
            ),
        }
        for account_id in account_ids:
            reason = reason.replace(account_id, "***")
        return reason

    def _validate_activity(
        self,
        full: _FullRound,
        activity: ActivityEvidence | None,
        start: date,
        end: date,
        *,
        read_error: str | None = None,
    ) -> None:
        try:
            if activity is None:
                raise Rejected(Problem("read_failed", read_error or "未取得完整委托和成交证据"))
            if read_error is not None and not activity.complete:
                session = self.terminal.session
                if session is not None and activity.account_id != session.account_id:
                    raise Rejected(Problem("blocked", "终端活动账户身份不一致"))
                raise Rejected(Problem("read_failed", read_error))
            self.terminal.activity_evidence(activity, start, end)
            full.identity = full.activity = _VERIFIED
        except Rejected as exc:
            full.activity = _failed(exc.problem.message)
            if exc.problem.code == "blocked":
                full.identity = _failed(exc.problem.message)
                raise
            full.activity_error = exc

    def _require_asset_reads(
        self, full: _FullRound, *, tx: Connection | None = None, account: AccountSnapshot | None = None
    ) -> None:
        checks = {("cash", "", ""): full.cash, ("holdings", "", ""): full.holdings}
        missing = {scope for scope, check in checks.items() if check.state != "verified"}
        if missing:
            if tx is not None and account is not None and full.holdings == _VERIFIED:
                # 人工成交尚未归属时也要约束本轮持仓明显变坏的证券，避免旧基准继续准入。
                missing.update(("security", s.market, s.code) for s in self.ledger.unconfirmed_holdings(tx, account))
            reason = "；".join(check.reason for check in checks.values() if check.reason)
            raise AccountDifference(missing, reason, retryable=True)

    @staticmethod
    def _known(tx: Connection, account_id: str) -> dict[ExternalOrderReference, Order]:
        origins = {oid: date.fromisoformat(day) for oid, day in tx.execute("SELECT id,day FROM ex_origin")}
        return {
            ExternalOrderReference(account_id, origins[o.order_id], o.external_order_id): o
            for o in ORDERS.select(tx)
            if o.external_order_id
        }

    def _asset_blockers(
        self, tx: Connection, full: _FullRound, account: AccountSnapshot
    ) -> dict[tuple[str, str, str], str]:
        cash_matches, mismatched_securities = self.ledger.account_totals_match(tx, account)
        blockers = {}
        if full.cash.reason:
            blockers[("cash", "", "")] = full.cash.reason
        elif not cash_matches:
            reason = "账户现金与规则费用账本有未解释差额"
            full.cash = _failed(reason)
            full.needs_review = True
            blockers[("cash", "", "")] = reason
        if full.holdings.reason:
            blockers[("holdings", "", "")] = full.holdings.reason
        elif mismatched_securities:
            reason = "账户持仓与成交账本有未解释差额"
            full.holdings = _failed(reason)
            full.needs_review = True
            blockers.update({("security", s.market, s.code): reason for s in mismatched_securities})
        return blockers
