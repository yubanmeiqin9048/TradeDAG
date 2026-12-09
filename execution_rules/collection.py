"""
统一全账户采集、原单核对、人工成交归属与连续历史覆盖。
"""

from __future__ import annotations

from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from threading import Lock
from typing import cast

from pydantic import TypeAdapter

from app.plugin_api.terminal import (
    ActivityEvidence,
    ExternalOrderReference,
    FillEvidence,
    QueryEvidence,
    ReconciliationEvidence,
)
from contracts.common import Problem, Rejected
from contracts.execution import Order, Plan
from contracts.ledger import (
    AccountBaseline,
    AccountReconciliation,
    AccountSnapshot,
    CashSync,
    ReconciliationCheck,
    ReconciliationChecks,
)
from contracts.runtime import ReadTx, WriteTx
from portfolio.external import external_identity
from portfolio.ledger import WorkbenchLedger
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn
from storage.account_state import resource_revision

from .rules import BEIJING
from .service import AccountRefreshNeeded, WorkbenchExecution
from .store import ORDERS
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
_TRACKING_READ_FAILURE = "原单跟踪读取失败："


def _failed(reason: str) -> ReconciliationCheck:
    return ReconciliationCheck("failed", reason)


def _activity_sort_key(item: FillEvidence) -> tuple[datetime, str]:
    return cast(datetime, item.occurred_at), external_identity(item)


@dataclass
class _FullRound:
    identity: ReconciliationCheck = _UNVERIFIED
    activity: ReconciliationCheck = _UNVERIFIED
    cash: ReconciliationCheck = _UNVERIFIED
    holdings: ReconciliationCheck = _UNVERIFIED
    freezes: ReconciliationCheck = _UNVERIFIED
    snapshot: AccountSnapshot | None = None
    cash_sync: CashSync | None = None
    needs_review: bool = False
    activity_error: Rejected | None = None

    def save(self, tx: WriteTx, checked_at: datetime) -> AccountReconciliation:
        conn = legacy_write_conn(tx)
        checks = ReconciliationChecks(self.identity, self.activity, self.cash, self.holdings, self.freezes)
        complete = all(
            check.state == "verified"
            for check in (self.identity, self.activity, self.cash, self.holdings, self.freezes)
        )
        row = conn.execute("SELECT covered FROM wb_collection WHERE id=1").fetchone()
        result = AccountReconciliation(
            complete,
            checked_at,
            date.fromisoformat(row[0]) if row and row[0] else None,
            checks,
            self.snapshot,
            self.cash_sync,
        )
        conn.execute(
            "INSERT INTO wb_reconciliation VALUES(1,?) ON CONFLICT(id) DO UPDATE SET result=excluded.result",
            (TypeAdapter(AccountReconciliation).dump_json(result).decode(),),
        )
        return result


class AccountCollection:
    """
    同一账户一轮只读一次整表；失败不推进水位，不解除未知原单预占。
    """

    def __init__(self, execution: WorkbenchExecution, ledger: WorkbenchLedger, terminal: WorkbenchTerminal) -> None:
        self.execution, self.ledger, self.terminal = execution, ledger, terminal
        self.uow, self.clock = execution.uow, execution.clock
        self._lock = Lock()
        self._full_lock = Lock()
        self._in_flight: tuple[date, int, Future[AccountReconciliation]] | None = None
        self._generation = 0
        self._completed: tuple[date, int] | None = None
        self._retry_at: datetime | None = None
        self._needs_review: tuple[date, int] | None = None
        self._retryable_scopes: set[tuple[str, str, str]] = set()
        self._finished: datetime | None = None
        self._tracking_delay = _TRACKING_INTERVAL
        self._manual: tuple[FillEvidence, ...] = ()
        self._observed: datetime | None = None
        with self.uow.write() as tx:
            legacy_write_conn(tx).execute(
                "UPDATE wb_collection SET checked=NULL,reason='重启后等待连续补采和账户核对' WHERE id=1"
            )

    def require_submission(self, tx: ReadTx, plan: Plan) -> None:
        """
        使用当前连接的同日核对基准与计划相关的阻断证据决定准入。
        """
        self._require_basis(tx)
        blockers = legacy_read_conn(tx).execute("SELECT scope,market,code,reason FROM wb_collection_blocker").fetchall()
        relevant = [
            ((scope, market, code), reason)
            for scope, market, code, reason in blockers
            if scope == "all"
            or (scope == "cash" and plan.side == "buy")
            or (scope == "holdings" and plan.side == "sell")
            or (scope == "security" and (market, code) == (plan.position.security.market, plan.position.security.code))
        ]
        if relevant:
            reason = "；".join(sorted({text for _, text in relevant}))
            with self._full_lock:
                retryable = all(key in self._retryable_scopes for key, _ in relevant)
            if retryable:
                raise AccountRefreshNeeded(reason)
            raise Rejected(Problem("read_failed", reason))

    def require_allocation(self, tx: ReadTx, result: AccountReconciliation) -> None:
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
        reasons = [
            row[0]
            for row in legacy_read_conn(tx).execute("SELECT DISTINCT reason FROM wb_collection_blocker ORDER BY reason")
        ]
        if reasons:
            raise Rejected(Problem("read_failed", f"归属未确认：{'；'.join(reasons)}"))

    def _require_basis(self, tx: ReadTx) -> None:
        with self._full_lock:
            reason = self._basis_wait_reason(self.clock.now())
        if reason:
            row = legacy_read_conn(tx).execute("SELECT reason FROM wb_collection WHERE id=1").fetchone()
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
            return self._lifecycle_due(now) and not (self._in_flight is not None and self._in_flight[:2] == coverage)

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
    ) -> AccountReconciliation | None:
        with self._full_lock:
            if reconnect:
                self._generation += 1
                self._retry_at = None
            if automatic_at is not None and not self._lifecycle_due(automatic_at):
                return None
            coverage = (self.clock.now().astimezone(BEIJING).date(), self._generation)
            if self._in_flight is not None and self._in_flight[:2] == coverage:
                pending = self._in_flight[2]
                leader = False
            else:
                pending = Future()
                self._in_flight = (*coverage, pending)
                leader = True
        if not leader:
            timeout = None if deadline is None else max(0, (deadline - self.clock.now()).total_seconds())
            try:
                return pending.result(timeout=timeout)
            except TimeoutError as exc:
                raise Rejected(Problem("timeout", "固定计划期限内未等到完整账户核对")) from exc
        budget = None if deadline is None else max(0, (deadline - self.clock.now()).total_seconds())
        acquired = self._lock.acquire() if budget is None else self._lock.acquire(timeout=budget)
        if not acquired:
            error = Rejected(Problem("timeout", "固定计划期限内未取得完整核对槽"))
            with self._full_lock:
                if self._in_flight is not None and self._in_flight[2] is pending:
                    self._in_flight = None
                pending.set_exception(error)
            raise error
        try:
            day = self.clock.now().astimezone(BEIJING).date()
            generation = coverage[1]
            full = _FullRound()
            try:
                _, result, _ = self._run(full=full, deadline=deadline, generation=generation)
            except Exception as exc:
                with self._full_lock:
                    if self._in_flight is not None and self._in_flight[2] is pending:
                        self._in_flight = None
                    pending.set_exception(exc)
                raise
            assert result is not None
            if self._observed is not None:
                self._finished = self.clock.now()
                self._tracking_delay = _TRACKING_INTERVAL
            with self._full_lock:
                if self._in_flight is not None and self._in_flight[2] is pending:
                    self._in_flight = None
                if generation == self._generation:
                    completed_day = result.checked_at.astimezone(BEIJING).date()
                    if result.complete and result.covered_through == completed_day:
                        self._completed = completed_day, generation
                        self._retry_at = self._needs_review = None
                    elif full.needs_review:
                        self._needs_review = day, generation
                    else:
                        self._needs_review = None
                        self._retry_at = self.clock.now() + _RETRY_DELAY
                pending.set_result(result)
            return result
        finally:
            self._lock.release()

    def check_resources(self, plan: Plan, deadline: datetime) -> None:
        """
        在计划原期限内执行完整账户核对；共享同在途完整核对，不延长固定计划原期限。
        """
        with self._full_lock:
            generation = self._generation
        result = self._reconcile(deadline=deadline)
        assert result is not None
        if self._generation != generation:
            raise Rejected(Problem("busy", "核对期间已重连，等待当前账户核对"))
        if not result.complete:
            checks = result.checks
            reason = next((c.reason for c in (checks.identity, checks.activity, checks.freezes) if c.reason), None)
            if reason and self.clock.now() >= deadline:
                raise Rejected(Problem("timeout", reason))
            with self.uow.read() as tx:
                self.require_submission(tx, plan)

    def _block(self, scope: tuple[str, str, str], reason: str, *, retryable: bool = False) -> None:
        with self.uow.write() as tx:
            legacy_write_conn(tx).execute(
                "INSERT OR REPLACE INTO wb_collection_blocker VALUES(?,?,?,?)", (*scope, reason)
            )
        with self._full_lock:
            if retryable:
                self._retryable_scopes.add(scope)
            elif scope == ("all", "", ""):
                self._retryable_scopes.clear()
            else:
                self._retryable_scopes.discard(scope)

    def identity_failed(self) -> None:
        """
        原生操作点核验到错误的账户身份时，阻止新委托直到重新核对。
        """
        self._block(("all", "", ""), "终端原账户或日期核验失败，等待完整账户核对", retryable=False)

    def block_rejected_resource(self, tx: WriteTx, plan: Plan) -> None:
        """
        在拒单落盘事务内限制相应资源，保留同范围原有的核对阻断。
        """
        security = plan.position.security
        scope = ("cash", "", "") if plan.side == "buy" else ("security", security.market, security.code)
        inserted = (
            legacy_write_conn(tx)
            .execute(
                "INSERT OR IGNORE INTO wb_collection_blocker VALUES(?,?,?,?)",
                (*scope, "终端资源不足拒单，等待相关资源核对"),
            )
            .rowcount
        )
        if inserted:
            with self._full_lock:
                self._retryable_scopes.add(scope)

    def status_evidence(self) -> tuple[datetime | None, str | None]:
        """
        返回保存的活动核对时间和当前限制原因，供宿主展示。
        """
        with self.uow.read() as tx:
            conn = legacy_read_conn(tx)
            row = conn.execute("SELECT checked,reason FROM wb_collection WHERE id=1").fetchone()
            blockers = [r[0] for r in conn.execute("SELECT DISTINCT reason FROM wb_collection_blocker ORDER BY reason")]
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
        合并到期原单的账户活动需求，重叠补采实际遗漏日期；发现外部成交或证据矛盾时直接转为完整核对。
        """
        needs_full = False
        if not self._lock.acquire(blocking=False):
            return ()
        try:
            if not self._tracking_due(self.clock.now()):
                return ()
            try:
                results, _, needs_full = self._run()
            finally:
                self._finished = self.clock.now()
                self._tracking_delay = (
                    min(self._tracking_delay * 2, _MAX_TRACKING_BACKOFF)
                    if self._observed is None
                    else _TRACKING_INTERVAL
                )
        finally:
            self._lock.release()
        if needs_full:
            self._reconcile()
        return results

    def _run(
        self,
        *,
        full: _FullRound | None = None,
        deadline: datetime | None = None,
        generation: int | None = None,
    ) -> tuple[tuple[Order, ...], AccountReconciliation | None, bool]:
        self._reset_round()
        try:
            return self._collect(full=full, deadline=deadline, generation=generation)
        except Exception as exc:  # noqa: BLE001 — 采集失败留水位，公开脱敏原因并等待下一轮。
            reason = exc.problem.message if isinstance(exc, Rejected) else "账户活动采集失败或历史能力不可用，等待核对"
            tracking_read_failed = (
                full is None
                and self._observed is None
                and (not isinstance(exc, Rejected) or exc.problem.code != "blocked")
            )
            retryable = tracking_read_failed or (
                isinstance(exc, AccountDifference)
                and exc.retryable
                or (
                    isinstance(exc, Rejected)
                    and not isinstance(exc, AccountDifference)
                    and exc.problem.code in ("read_failed", "timeout", "busy")
                )
            )
            with self.uow.write() as tx:
                conn = legacy_write_conn(tx)
                if (
                    full is not None
                    and not full.activity.reason
                    and isinstance(exc, Rejected)
                    and exc.problem.code in ("read_failed", "timeout", "busy")
                ):
                    full.activity = _failed(reason)
                conn.execute(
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
                if tracking_read_failed:
                    conn.execute(
                        "INSERT OR IGNORE INTO wb_collection_blocker VALUES('all','','',?)",
                        (f"{_TRACKING_READ_FAILURE}{reason}",),
                    )
                    with self._full_lock:
                        self._retryable_scopes.add(("all", "", ""))
                elif not isinstance(exc, Rejected) or exc.problem.code != "busy":
                    if (
                        isinstance(exc, AccountDifference)
                        and full is not None
                        and full.cash.state == "verified"
                        and ("cash", "", "") not in scopes
                    ):
                        conn.execute("DELETE FROM wb_collection_blocker WHERE scope='cash'")
                    conn.executemany(
                        "INSERT OR REPLACE INTO wb_collection_blocker VALUES(?,?,?,?)",
                        ((*scope, reason) for scope in scopes),
                    )
                    with self._full_lock:
                        if retryable:
                            self._retryable_scopes.update(scopes)
                        else:
                            self._retryable_scopes.difference_update(scopes)
                            if ("all", "", "") in scopes:
                                self._retryable_scopes.clear()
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
                    return (), full.save(tx, self.clock.now()), False
                if self._observed is not None:
                    conn.execute("UPDATE wb_collection SET checked=? WHERE id=1", (self._observed.isoformat(),))
            return (), None, False

    def _reset_round(self) -> None:
        self._manual = ()
        self._observed = None

    def _collect(
        self,
        *,
        full: _FullRound | None,
        deadline: datetime | None = None,
        generation: int | None = None,
    ) -> tuple[tuple[Order, ...], AccountReconciliation | None, bool]:
        started = self.clock.now()
        today = started.astimezone(BEIJING).date()
        generation = self._generation if generation is None else generation
        with self.uow.read() as tx:
            conn = legacy_read_conn(tx)
            row = conn.execute("SELECT baseline,covered FROM wb_collection WHERE id=1").fetchone()
            local = ORDERS.select(tx)
            origins = {oid: date.fromisoformat(day) for oid, day in conn.execute("SELECT id,day FROM ex_origin")}
        baseline = datetime.fromisoformat(row[0]) if row and row[0] else None
        start = date.fromisoformat(row[1]) if row and row[1] else today
        unresolved = tuple(o for o in local if o.reconciliation != "reconciled")
        if unresolved:
            start = min(start, *(origins[o.order_id] for o in unresolved))
        for order in unresolved:
            if order.external_order_id is None and self.execution.activity_covers(order.order_id, started):
                self.execution.query_order(order.order_id, deadline=deadline)
        if deadline is None:
            months = (today.year - start.year) * 12 + today.month - start.month + 1
            deadline = started + timedelta(seconds=min(120, months * 4 + 8))
        tracked = {o.order_id for o in local if self.execution.activity_covers(o.order_id, started)}
        account = None
        revision_before_capture = None
        evidence = full or _FullRound()
        if full is not None:
            with self.uow.read() as tx:
                revision_before_capture = resource_revision(tx)
            activity, account = self._measure(evidence, start, today, deadline, revision_before_capture)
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
        with self.uow.read() as tx:
            conn = legacy_read_conn(tx)
            remaining = tuple(o for o in ORDERS.select(tx) if o.reconciliation == "needs_evidence")
            unseen = tuple(
                f
                for f in activity.fills
                if f.reference not in known
                and not conn.execute("SELECT 1 FROM wb_activity_seen WHERE id=?", (external_identity(f),)).fetchone()
            )
            revision = resource_revision(tx)
            if revision_before_capture is not None and revision_before_capture != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
        self._manual = unseen
        if full is None and (baseline is None or unseen or contradicted):
            if unseen and any(o.external_order_id is None for o in remaining):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            return tuple(results), None, True
        if remaining and (
            baseline is None
            or ((full is not None or unseen or contradicted) and any(o.acceptance == "accepted" for o in remaining))
        ):
            raise Rejected(Problem("read_failed", "原单累计与逐笔尚未核清，等待有效证据"))
        if full is not None and account is None:
            raise Rejected(Problem("read_failed", "未取得资产核对证据"))
        adapter = TypeAdapter(FillEvidence)
        with self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            if generation != self._generation:
                raise Rejected(Problem("busy", "核对期间已重连，等待当前账户核对"))
            if resource_revision(tx) != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
            current = ORDERS.select(tx)
            known = self._known(tx, activity.account_id)
            manual = [f for f in activity.fills if f.reference not in known]
            fresh = []
            for fill in manual:
                seen = conn.execute(
                    "SELECT evidence FROM wb_activity_seen WHERE id=?", (external_identity(fill),)
                ).fetchone()
                if seen is None:
                    fresh.append(fill)
                elif adapter.validate_json(seen[0]) != fill:
                    raise Rejected(Problem("insufficient_evidence", "历史成交身份出现矛盾事实"))
            if fresh and any(
                o.external_order_id is None and o.send_state != "not_sent" and o.reconciliation != "reconciled"
                for o in current
            ):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            if full is not None:
                if account is None or full.freezes != _VERIFIED:
                    raise AccountDifference({("all", "", "")}, full.freezes.reason or "冻结证据不可用", retryable=True)
                if baseline is None:
                    self._require_asset_reads(full)
                elif fresh:
                    self._require_asset_reads(full, tx=tx, account=account)
            baseline_established = baseline is None
            unassigned_before: Decimal | None = None
            sync_delta: Decimal | None = None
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
                ordered_fresh = tuple(sorted(fresh, key=_activity_sort_key))
                for item in ordered_fresh:
                    occurred_at, _ = _activity_sort_key(item)
                    if occurred_at <= baseline:
                        raise AccountDifference(
                            {("cash", "", ""), ("security", item.security.exchange.value, item.security.code)},
                            "出现基准覆盖中未记录的旧成交，须核对基准完整性",
                        )
                if ordered_fresh:
                    assert account is not None
                    assert account.available_cash is not None and account.frozen_cash is not None
                    unassigned_before, sync_delta = self.ledger.stage_external_cash_for_fills(
                        tx, ordered_fresh, account.available_cash + account.frozen_cash
                    )
                    for item in ordered_fresh:
                        self.ledger.apply_external_fill(tx, item)
            blockers: dict[tuple[str, str, str], str] = {}
            retryable_blockers: set[tuple[str, str, str]] = set()
            if full is not None and account is not None and baseline is not None:
                blockers, retryable_blockers = self._asset_blockers(tx, full, account)
                if blockers and (fresh or contradicted):
                    if contradicted:
                        blockers.setdefault(("cash", "", ""), "账户活动与已核清原单矛盾")
                    raise AccountDifference(set(blockers), "；".join(dict.fromkeys(blockers.values())))
            if full is not None and contradicted:
                raise Rejected(Problem("insufficient_evidence", "账户活动与已核清原单矛盾"))
            checked_at = self.clock.now()
            if full is not None and account is not None:
                if not baseline_established and full.cash == _VERIFIED:
                    full.cash_sync = self.ledger.sync_unassigned_cash(
                        tx,
                        account,
                        checked_at,
                        previous_unassigned=unassigned_before,
                        delta_override=sync_delta,
                        record_zero=True,
                    )
                full.snapshot = replace(account, resource_revision=resource_revision(tx))
                if not blockers:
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
            for fill in activity.fills:
                conn.execute(
                    "INSERT OR IGNORE INTO wb_activity_seen VALUES(?,?)",
                    (external_identity(fill), adapter.dump_json(fill).decode()),
                )
            if (full is not None and not blockers) or (full is None and self._completed == (today, generation)):
                conn.execute(
                    "INSERT INTO wb_collection VALUES(1,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET baseline=excluded.baseline,covered=excluded.covered,checked=excluded.checked,reason=NULL",
                    (baseline.isoformat(), today.isoformat(), checked_at.isoformat()),
                )
            else:
                conn.execute("UPDATE wb_collection SET checked=? WHERE id=1", (checked_at.isoformat(),))
            if full is not None:
                conn.execute("DELETE FROM wb_collection_blocker")
                conn.executemany(
                    "INSERT INTO wb_collection_blocker VALUES(?,?,?,?)",
                    ((*key, reason) for key, reason in blockers.items()),
                )
                with self._full_lock:
                    self._retryable_scopes = set(retryable_blockers)
                if blockers:
                    conn.execute(
                        "UPDATE wb_collection SET reason=? WHERE id=1", ("；".join(dict.fromkeys(blockers.values())),)
                    )
            else:
                conn.execute(
                    "DELETE FROM wb_collection_blocker WHERE scope='all' AND reason LIKE ?",
                    (f"{_TRACKING_READ_FAILURE}%",),
                )
                with self._full_lock:
                    self._retryable_scopes.discard(("all", "", ""))
            result = full.save(tx, checked_at) if full is not None else None
        return tuple(results), result, False

    def _measure(
        self,
        full: _FullRound,
        start: date,
        end: date,
        deadline: datetime,
        revision: int,
    ) -> tuple[ActivityEvidence, AccountSnapshot | None]:
        try:
            evidence = self.terminal.reconciliation(start, end, deadline)
        except Rejected as exc:
            if exc.problem.code == "blocked":
                full.identity = _failed(exc.problem.message)
            else:
                full.activity = _failed(exc.problem.message)
            raise
        activity_failure = self._sanitize_error(evidence.activity_error, evidence)
        self._validate_activity(full, evidence.activity, start, end, read_error=activity_failure)
        activity_error = full.activity_error
        if evidence.account is None:
            full.cash = full.holdings = full.freezes = _failed("未取得资产核对证据")
        else:
            try:
                full.snapshot = self.terminal.account_evidence(evidence.account, revision)
            except Rejected as exc:
                if exc.problem.code == "blocked":
                    full.identity = _failed(exc.problem.message)
                    raise
                full.cash = full.holdings = full.freezes = _failed(exc.problem.message)
            else:
                full.identity = _VERIFIED
                full.cash = _VERIFIED if evidence.account.available_cash is not None else _failed("现金证据不可用")
                full.holdings = _VERIFIED if evidence.account.positions is not None else _failed("持仓证据不可用")
                full.freezes = _VERIFIED if evidence.account.freezes is not None else _failed("冻结证据不可用")
        if evidence.activity is None and activity_error is not None:
            raise activity_error
        assert evidence.activity is not None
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
        self, full: _FullRound, *, tx: ReadTx | None = None, account: AccountSnapshot | None = None
    ) -> None:
        checks = {("cash", "", ""): full.cash, ("holdings", "", ""): full.holdings}
        missing = {scope for scope, check in checks.items() if check.state != "verified"}
        if missing:
            if tx is not None and account is not None and full.holdings == _VERIFIED:
                missing.update(("security", s.market, s.code) for s in self.ledger.unconfirmed_holdings(tx, account))
            reason = "；".join(check.reason for check in checks.values() if check.reason)
            raise AccountDifference(missing, reason, retryable=True)

    @staticmethod
    def _known(tx: ReadTx, account_id: str) -> dict[ExternalOrderReference, Order]:
        origins = {
            oid: date.fromisoformat(day) for oid, day in legacy_read_conn(tx).execute("SELECT id,day FROM ex_origin")
        }
        return {
            ExternalOrderReference(account_id, origins[o.order_id], o.external_order_id): o
            for o in ORDERS.select(tx)
            if o.external_order_id
        }

    def _asset_blockers(
        self, tx: ReadTx, full: _FullRound, account: AccountSnapshot
    ) -> tuple[dict[tuple[str, str, str], str], set[tuple[str, str, str]]]:
        holdings_read_ok = full.holdings == _VERIFIED
        _, mismatched_securities = self.ledger.account_totals_match(tx, account)
        shortfall = self.ledger.cash_shortfall(tx, account)
        blockers: dict[tuple[str, str, str], str] = {}
        retryable: set[tuple[str, str, str]] = set()
        if full.cash.reason:
            blockers[("cash", "", "")] = full.cash.reason
            retryable.add(("cash", "", ""))
        elif shortfall is not None:
            measured_total, owned_cash = shortfall
            reason = (
                f"账户实测总现金 {measured_total:.2f} 元少于已归属单元现金合计 {owned_cash:.2f} 元，"
                f"亏空 {owned_cash - measured_total:.2f} 元"
            )
            full.cash = _failed(reason)
            full.needs_review = True
            blockers[("cash", "", "")] = reason
        if full.holdings.reason:
            blockers[("holdings", "", "")] = full.holdings.reason
            retryable.add(("holdings", "", ""))
        elif mismatched_securities:
            reason = "账户持仓与成交账本有未解释差额"
            full.holdings = _failed(reason)
            full.needs_review = True
            blockers.update({("security", s.market, s.code): reason for s in mismatched_securities})
        if blockers and holdings_read_ok:
            sellable_dropped = self.ledger.unconfirmed_holdings(tx, account) - mismatched_securities
            if sellable_dropped:
                drop_reason = "证券可卖量已低于当前基准，等待完整账户核对"
                all_retryable = set(blockers) == retryable
                for security in sellable_dropped:
                    scope = ("security", security.market, security.code)
                    blockers[scope] = drop_reason
                    if all_retryable:
                        retryable.add(scope)
        return blockers, retryable
