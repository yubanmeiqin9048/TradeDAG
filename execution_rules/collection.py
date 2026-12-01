"""
统一全账户采集、原单核对、人工成交归属与连续历史覆盖。
"""

from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlite3 import Connection
from threading import Lock

from pydantic import TypeAdapter

from app.terminal_api.models import ExternalOrderReference, FillEvidence
from app.terminal_api.plugin import QueryEvidence
from contracts.common import Problem, Rejected
from contracts.execution import Order, Plan
from contracts.ledger import AccountSnapshot
from portfolio.external import external_identity
from portfolio.ledger import WorkbenchLedger
from storage.account_state import resource_revision

from .rules import BEIJING
from .service import WorkbenchExecution
from .store import ORDERS
from .terminal import WorkbenchTerminal


class AccountDifference(Rejected):
    """
    核对得到的差异范围，须按实际差额资产阻断，不按本轮成交证券猜测。
    """

    def __init__(self, scopes: set[tuple[str, str, str]], reason: str) -> None:
        super().__init__(Problem("blocked", reason))
        self.scopes = scopes


class AccountCollection:
    """
    同一账户一轮只读一次整表；失败不推进水位，不解除未知原单预占。
    """

    def __init__(self, execution: WorkbenchExecution, ledger: WorkbenchLedger, terminal: WorkbenchTerminal) -> None:
        self.execution, self.ledger, self.terminal = execution, ledger, terminal
        self.uow, self.clock = execution.uow, execution.clock
        self._lock = Lock()
        self._finished: datetime | None = None
        self._manual: tuple[FillEvidence, ...] = ()
        self._observed: datetime | None = None
        with self.uow.write() as tx:
            tx.execute("UPDATE wb_collection SET checked=NULL,reason='重启后等待连续补采和账户核对' WHERE id=1")

    def require_submission(self, tx: Connection, plan: Plan) -> None:
        """
        仅连续补齐并核对账户后准入；未取得基准或中断超时保留固定计划等待。
        """
        row = tx.execute("SELECT baseline,checked,reason FROM wb_collection WHERE id=1").fetchone()
        blockers = tx.execute("SELECT scope,market,code,reason FROM wb_collection_blocker").fetchall()
        relevant = [
            reason
            for scope, market, code, reason in blockers
            if scope == "all"
            or (scope == "cash" and plan.side == "buy")
            or (scope == "security" and (market, code) == (plan.position.security.market, plan.position.security.code))
        ]
        if not row or not row[0] or not row[1] or relevant or (row[2] and not blockers):
            raise Rejected(Problem("read_failed", row[2] if row and row[2] else "等待账户基准及连续成交核对"))
        checked = datetime.fromisoformat(row[1])
        if (
            checked.astimezone(BEIJING).date() != self.clock.now().astimezone(BEIJING).date()
            or (self.clock.now() - checked).total_seconds() > 15
        ):
            raise Rejected(Problem("read_failed", "跨日后等待完整成交补采"))

    def reconnect(self) -> tuple[Order, ...]:
        """
        重连清除旧覆盖确认并立即核对，不能沿用上一轮的冷却期。
        """
        with self._lock, self.uow.write() as tx:
            self._finished = None
            tx.execute("UPDATE wb_collection SET checked=NULL,reason='重连后等待连续补采和账户核对' WHERE id=1")
        return self.execution.track_open()

    def collect(self) -> tuple[Order, ...]:
        """
        完成后五秒才开启下一轮，重叠补采实际遗漏日期，原子固定新分摊和成功覆盖。
        """
        if not self._lock.acquire(blocking=False):
            return ()
        started = False
        try:
            if self._finished is not None and (self.clock.now() - self._finished).total_seconds() < 5:
                return ()
            started = True
            self._manual = ()
            self._observed = None
            return self._collect()
        except Exception as exc:  # noqa: BLE001 — 采集失败留水位，公开脱敏原因并等待下一轮。
            reason = exc.problem.message if isinstance(exc, Rejected) else "账户活动采集失败或历史能力不可用，等待核对"
            with self.uow.write() as tx:
                tx.execute(
                    "INSERT INTO wb_collection(id,reason) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET reason=excluded.reason",
                    (reason,),
                )
                tx.execute("DELETE FROM wb_collection_blocker")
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
                tx.executemany(
                    "INSERT INTO wb_collection_blocker VALUES(?,?,?,?)", ((*scope, reason) for scope in scopes)
                )
                if self._observed is not None:
                    tx.execute("UPDATE wb_collection SET checked=? WHERE id=1", (self._observed.isoformat(),))
            return ()
        finally:
            if started:
                self._finished = self.clock.now()
            self._lock.release()

    def _collect(self) -> tuple[Order, ...]:
        today = self.clock.now().astimezone(BEIJING).date()
        with self.uow.read() as tx:
            row = tx.execute("SELECT baseline,covered,checked,reason FROM wb_collection WHERE id=1").fetchone()
            local = ORDERS.select(tx)
            origins = {oid: date.fromisoformat(day) for oid, day in tx.execute("SELECT id,day FROM ex_origin")}
        baseline = datetime.fromisoformat(row[0]) if row and row[0] else None
        start = date.fromisoformat(row[1]) if row and row[1] else today
        unresolved = tuple(o for o in local if o.reconciliation != "reconciled")
        if unresolved:
            start = min(start, *(origins[o.order_id] for o in unresolved))
        # 缺合同号只读原请求的迟到发送回报；不触发逐单整表采集。
        for order in unresolved:
            if order.external_order_id is None:
                self.execution.query_order(order.order_id)
        activity = self.terminal.activity(start, today, self.clock.now() + timedelta(seconds=5))
        self._observed = activity.observed_at
        external_orders = {o.reference: o for o in activity.orders}
        with self.uow.read() as tx:
            local = ORDERS.select(tx)
            origins = {oid: date.fromisoformat(day) for oid, day in tx.execute("SELECT id,day FROM ex_origin")}
        known = {
            ExternalOrderReference(activity.account_id, origins[o.order_id], o.external_order_id): o
            for o in local
            if o.external_order_id
        }
        classified = {o.order_id: o.external_order_id for o in local}
        results = []
        for reference, order in known.items():
            if order.reconciliation != "reconciled" or reference in external_orders:
                evidence = QueryEvidence(
                    external_orders.get(reference), tuple(f for f in activity.fills if f.reference == reference)
                )
                results.append(self.execution._observe(order.order_id, self.terminal.order_evidence(order, evidence)))
        # 本地原单先记账；人工归属在独立的同一事务中失败可回滚整个批次。
        with self.uow.read() as tx:
            remaining = tuple(o for o in ORDERS.select(tx) if o.reconciliation == "needs_evidence")
        manual = [f for f in activity.fills if f.reference not in known]
        if manual and any(o.external_order_id is None and o.send_state != "not_sent" for o in remaining):
            raise Rejected(Problem("blocked", "存在无合同号未知原单，不能把未关联成交确定为人工成交"))
        if remaining and (baseline is None or start != today):
            raise Rejected(Problem("read_failed", "原单累计与逐笔尚未核清，等待有效证据"))
        adapter = TypeAdapter(FillEvidence)
        with self.uow.read() as tx:
            fresh = [
                f
                for f in manual
                if not tx.execute("SELECT 1 FROM wb_activity_seen WHERE id=?", (external_identity(f),)).fetchone()
            ]
            revision = resource_revision(tx)
            reconciled_local = ORDERS.select(tx)
            if {o.order_id: o.external_order_id for o in reconciled_local} != classified:
                raise Rejected(Problem("busy", "人工成交分类期间本地原单身份变化，等待重新核对"))
            cash_blocked = tx.execute("SELECT 1 FROM wb_collection_blocker WHERE scope='cash'").fetchone() is not None
        self._manual = tuple(fresh)
        needs_account = (
            baseline is None or bool(fresh) or not row or not row[2] or bool(row[3]) or start != today or cash_blocked
        )
        account = None
        if needs_account:
            self.terminal.invalidate_account()
            account = self.terminal.account(self.clock.now() + timedelta(seconds=5))
        if baseline is None:
            # 首次快照读取不是原子操作；再采一次活动，期间有成交则拒绝建立混合时点基准。
            verified = self.terminal.activity(start, today, self.clock.now() + timedelta(seconds=5))
            if verified.fills != activity.fills or verified.orders != activity.orders:
                raise Rejected(Problem("busy", "建立账户基准期间活动变化，请重新采集"))
        with self.uow.write() as tx:
            if resource_revision(tx) != revision or ORDERS.select(tx) != reconciled_local:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
            current = ORDERS.select(tx)
            if (
                any(
                    o.external_order_id is None and o.send_state != "not_sent" and o.reconciliation != "reconciled"
                    for o in current
                )
                and fresh
            ):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            if baseline is None:
                if any(o.reconciliation != "reconciled" for o in ORDERS.select(tx)):
                    raise Rejected(Problem("blocked", "首次基准须先核清所有未决原单"))
                if account is None:
                    raise Rejected(Problem("read_failed", "基准缺少账户证据"))
                self.ledger.establish_external_baseline(tx, account)
                self.ledger.establish_external_fees(tx, tuple(manual))
                baseline = activity.observed_at
            else:
                for fill in sorted(
                    manual,
                    key=lambda f: (
                        f.fill_date,
                        f.occurred_at.isoformat() if f.occurred_at else "",
                        external_identity(f),
                    ),
                ):
                    identity = external_identity(fill)
                    seen = tx.execute("SELECT evidence FROM wb_activity_seen WHERE id=?", (identity,)).fetchone()
                    if seen:
                        if adapter.validate_json(seen[0]) != fill:
                            raise Rejected(Problem("insufficient_evidence", "历史成交身份出现矛盾事实"))
                        continue
                    if fill.occurred_at is None:
                        raise Rejected(Problem("insufficient_evidence", "缺少成交时间，无法确定基准边界"))
                    if fill.occurred_at <= baseline:
                        raise AccountDifference(
                            {("cash", "", ""), ("security", fill.security.exchange.value, fill.security.code)},
                            "出现基准覆盖中未记录的旧成交，须核对基准完整性",
                        )
                    self.ledger.apply_external_fill(tx, fill)
                if account is not None:
                    self._reconcile_assets(tx, account)
                    self.ledger.reconcile_differences(tx, account)
            for fill in activity.fills:
                tx.execute(
                    "INSERT OR IGNORE INTO wb_activity_seen VALUES(?,?)",
                    (external_identity(fill), adapter.dump_json(fill).decode()),
                )
            tx.execute(
                "INSERT INTO wb_collection VALUES(1,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET baseline=excluded.baseline,covered=excluded.covered,checked=excluded.checked,reason=NULL",
                (baseline.isoformat(), today.isoformat(), self.clock.now().isoformat()),
            )
            tx.execute("DELETE FROM wb_collection_blocker WHERE scope != 'cash'")
        if fresh:
            self.terminal.invalidate_account()
        return tuple(results)

    def _reconcile_assets(self, tx: Connection, account: AccountSnapshot) -> None:
        external_cash = Decimal(tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()[0])
        owned = sum((u.cash for u in self.ledger.units(tx, ())), Decimal(0))
        tx.execute("DELETE FROM wb_collection_blocker WHERE scope='cash'")
        if account.available_cash is None or account.frozen_cash is None:
            tx.execute("INSERT INTO wb_collection_blocker VALUES('cash','','','现金证据不可用，买入等待核对')")
        elif external_cash + owned != account.available_cash + account.frozen_cash:
            tx.execute("INSERT INTO wb_collection_blocker VALUES('cash','','','账户现金与规则费用账本有未解释差额')")
        expected = Counter()
        for lot in self.ledger.lots(tx, ()):
            expected[(lot.position.security.market, lot.position.security.code)] += lot.remaining_shares
        for market, code, shares in tx.execute("SELECT market,code,shares FROM wb_external_lot WHERE shares>0"):
            expected[(market, code)] += shares
        actual = Counter({(h.security.market, h.security.code): h.shares for h in account.holdings})
        if expected != actual:
            scopes = {
                ("security", market, code)
                for market, code in expected.keys() | actual.keys()
                if expected[(market, code)] != actual[(market, code)]
            }
            scopes.add(("cash", "", ""))
            raise AccountDifference(scopes, "账户持仓与成交账本有未解释差额")
