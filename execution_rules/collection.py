"""
统一全账户采集、原单核对、人工成交归属与连续历史覆盖。
"""

from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlite3 import Connection
from threading import Lock
from typing import cast

from pydantic import TypeAdapter

from app.terminal_api.models import ExternalOrderReference, FillEvidence
from app.terminal_api.plugin import ActivityEvidence, CashTransferEvidence, QueryEvidence
from contracts.common import Problem, Rejected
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


_VERIFIED = ReconciliationCheck("verified", None)
_UNVERIFIED = ReconciliationCheck("unverified", "本轮未能核验")


def _failed(reason: str) -> ReconciliationCheck:
    return ReconciliationCheck("failed", reason)


def _activity_sort_key(item: FillEvidence | CashTransferEvidence) -> tuple[datetime, str]:
    if isinstance(item, CashTransferEvidence):
        return item.occurred_at, item.transfer_id
    return cast(datetime, item.occurred_at), external_identity(item)


@dataclass
class _FullRound:
    identity: ReconciliationCheck = _UNVERIFIED
    activity: ReconciliationCheck = _UNVERIFIED
    cash: ReconciliationCheck = _UNVERIFIED
    holdings: ReconciliationCheck = _UNVERIFIED
    freezes: ReconciliationCheck = _UNVERIFIED
    snapshot: AccountSnapshot | None = None
    transfers: tuple[CashTransferEvidence, ...] = ()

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


class AccountCollection:
    """
    同一账户一轮只读一次整表；失败不推进水位，不解除未知原单预占。
    """

    def __init__(self, execution: WorkbenchExecution, ledger: WorkbenchLedger, terminal: WorkbenchTerminal) -> None:
        self.execution, self.ledger, self.terminal = execution, ledger, terminal
        self.uow, self.clock = execution.uow, execution.clock
        self._lock = Lock()
        self._full_lock = Lock()
        self._full: dict[date, Future[AccountReconciliation]] = {}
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
            or (scope == "holdings" and plan.side == "sell")
            or (scope == "security" and (market, code) == (plan.position.security.market, plan.position.security.code))
        ]
        if not row or not row[0] or not row[1] or relevant:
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

    def reconcile(self) -> AccountReconciliation:
        """
        立即完成活动、成交归属和资产核对；同时在途的完整核对共用同一次实测。
        """
        day = self.clock.now().astimezone(BEIJING).date()
        with self._full_lock:
            pending = self._full.get(day)
            if pending is None:
                self._full[day] = pending = Future()
                leader = True
            else:
                leader = False
        if not leader:
            return pending.result()
        try:
            with self._lock:
                full = _FullRound()
                _, result = self._run(full=full)
            assert result is not None
        except Exception as exc:
            with self._full_lock:
                self._full.pop(day)
                pending.set_exception(exc)
            raise
        else:
            with self._full_lock:
                self._full.pop(day)
                pending.set_result(result)
            return result

    def collect(self) -> tuple[Order, ...]:
        """
        完成后五秒才开启下一轮，重叠补采实际遗漏日期，原子固定新分摊和成功覆盖。
        """
        if not self._lock.acquire(blocking=False):
            return ()
        try:
            if self._finished is not None and (self.clock.now() - self._finished).total_seconds() < 5:
                return ()
            return self._run()[0]
        finally:
            self._lock.release()

    def _run(self, *, full: _FullRound | None = None) -> tuple[tuple[Order, ...], AccountReconciliation | None]:
        self._reset_round()
        try:
            return self._collect(full=full)
        except Exception as exc:  # noqa: BLE001 — 采集失败留水位，公开脱敏原因并等待下一轮。
            reason = exc.problem.message if isinstance(exc, Rejected) else "账户活动采集失败或历史能力不可用，等待核对"
            with self.uow.write() as tx:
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
                if not isinstance(exc, Rejected) or exc.problem.code != "busy":
                    tx.execute("DELETE FROM wb_collection_blocker")
                    tx.executemany(
                        "INSERT INTO wb_collection_blocker VALUES(?,?,?,?)", ((*scope, reason) for scope in scopes)
                    )
                if full is not None:
                    if all(
                        check.state == "verified"
                        for check in (full.identity, full.activity, full.cash, full.holdings, full.freezes)
                    ):
                        full.activity = _failed(reason)
                    return (), full.save(tx, self.clock.now())
                if self._observed is not None:
                    tx.execute("UPDATE wb_collection SET checked=? WHERE id=1", (self._observed.isoformat(),))
            return (), None
        finally:
            self._finished = self.clock.now()

    def _reset_round(self) -> None:
        self._manual = ()
        self._observed = None

    def _collect(self, *, full: _FullRound | None) -> tuple[tuple[Order, ...], AccountReconciliation | None]:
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
        deadline = self.clock.now() + timedelta(seconds=5)
        account = None
        revision_before_capture = None
        if full is not None:
            with self.uow.read() as tx:
                revision_before_capture = resource_revision(tx)
            activity, account = self._measure(full, start, today, deadline, revision_before_capture)
        else:
            activity = self.terminal.activity(start, today, deadline)
        self._observed = activity.observed_at
        external_orders = {o.reference: o for o in activity.orders}
        with self.uow.read() as tx:
            known = self._known(tx, activity.account_id)
        results = []
        contradicted = False
        for reference, order in known.items():
            if order.reconciliation != "reconciled" or reference in external_orders:
                evidence = QueryEvidence(
                    external_orders.get(reference), tuple(f for f in activity.fills if f.reference == reference)
                )
                observed, conflict, revision_before_capture = self.execution.observe_collection(
                    order.order_id, self.terminal.order_evidence(order, evidence), revision_before_capture
                )
                results.append(observed)
                contradicted = contradicted or conflict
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
            revision = resource_revision(tx)
            if revision_before_capture is not None and revision_before_capture != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
            cash_blocked = tx.execute("SELECT 1 FROM wb_collection_blocker WHERE scope='cash'").fetchone() is not None
        # 结果未知的原单可随现有基准继续预占。已获受理但累计明细未齐时不能把差额纳入新基准。
        if remaining and (
            baseline is None
            or (full is None and start != today)
            or (full is not None and any(o.acceptance == "accepted" for o in remaining))
        ):
            raise Rejected(Problem("read_failed", "原单累计与逐笔尚未核清，等待有效证据"))
        self._manual = unseen
        # 已核清原单出现矛盾成交时不入账，须读取账户由资产核对按证券和现金阻断真实偏差。
        needs_account = (
            baseline is None
            or bool(unseen)
            or contradicted
            or not row
            or not row[2]
            or bool(row[3])
            or start != today
            or cash_blocked
        )
        if needs_account and full is None:
            self.terminal.invalidate_account()
            account = self.terminal.account(self.clock.now() + timedelta(seconds=5))
        if full is not None and account is None:
            raise Rejected(Problem("read_failed", "未取得资产核对证据"))
        if full is not None:
            scopes = {
                (scope, "", "")
                for scope, check in (("cash", full.cash), ("holdings", full.holdings), ("all", full.freezes))
                if check.state != "verified"
            }
            if scopes:
                reason = "；".join(check.reason for check in (full.cash, full.holdings, full.freezes) if check.reason)
                raise AccountDifference(scopes, reason)
        adapter = TypeAdapter(FillEvidence)
        with self.uow.write() as tx:
            if resource_revision(tx) != revision:
                raise Rejected(Problem("busy", "采集期间本地原单或资源变化，等待重新核对"))
            current = ORDERS.select(tx)
            if full is not None and {o.order_id for o in current} != {o.order_id for o in local}:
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
                    raise Rejected(Problem("insufficient_evidence", "历史成交身份出现矛盾事实"))
            if fresh and any(
                o.external_order_id is None and o.send_state != "not_sent" and o.reconciliation != "reconciled"
                for o in current
            ):
                raise Rejected(Problem("blocked", "仍有未知本地原单，不能自动归属外部成交"))
            transfers = ()
            if full is not None:
                try:
                    transfers = self._new_transfers(tx, full.transfers)
                except AccountDifference as exc:
                    full.cash = _failed(exc.problem.message)
                    raise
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
                # 按实际发生时间依次分摊；转入资金只能用于其后的人工买入。
                for item in sorted([*fresh, *transfers], key=_activity_sort_key):
                    occurred_at, _ = _activity_sort_key(item)
                    if isinstance(item, CashTransferEvidence):
                        if occurred_at > baseline:
                            self._credit_transfer(tx, item.amount)
                    elif occurred_at <= baseline:
                        raise AccountDifference(
                            {("cash", "", ""), ("security", item.security.exchange.value, item.security.code)},
                            "出现基准覆盖中未记录的旧成交，须核对基准完整性",
                        )
                    else:
                        self.ledger.apply_external_fill(tx, item)
                if account is not None:
                    try:
                        self._reconcile_assets(tx, account, disputed_cash=contradicted)
                    except AccountDifference as exc:
                        if full is not None:
                            full.holdings = _failed(exc.problem.message)
                        raise
                    cash_problem = tx.execute("SELECT reason FROM wb_collection_blocker WHERE scope='cash'").fetchone()
                    if full is not None and cash_problem is not None:
                        full.cash = _failed(cash_problem[0])
                        raise AccountDifference({("cash", "", "")}, cash_problem[0])
                    if full is None:
                        self.ledger.reconcile_differences(tx, account)
            if full is not None and contradicted:
                raise Rejected(Problem("insufficient_evidence", "账户活动与已核清原单矛盾"))
            if full is not None and account is not None:
                full.snapshot = replace(account, resource_revision=resource_revision(tx))
                self.ledger.save_reconciled_account(tx, full.snapshot)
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
            result = full.save(tx, self.clock.now()) if full is not None else None
            if result and result.complete and result.snapshot:
                self.ledger.save_account_baseline(
                    tx,
                    AccountBaseline(
                        result.snapshot.account_snapshot_id,
                        result.snapshot.received_at,
                        result.checked_at,
                        activity.observed_at,
                        start,
                        today,
                        resource_revision(tx),
                    ),
                )
        if fresh:
            self.terminal.invalidate_account()
        return tuple(results), result

    def _measure(
        self, full: _FullRound, start: date, end: date, deadline: datetime, revision: int
    ) -> tuple[ActivityEvidence, AccountSnapshot | None]:
        try:
            evidence = self.terminal.reconciliation(start, end, deadline)
        except Rejected as exc:
            if exc.problem.code == "blocked":
                full.identity = _failed(exc.problem.message)
            else:
                full.activity = _failed(exc.problem.message)
            raise
        activity_error = None
        try:
            if evidence.activity is None:
                raise Rejected(Problem("read_failed", "未取得完整委托和成交证据"))
            self.terminal.activity_evidence(evidence.activity, start, end)
            full.identity = full.activity = _VERIFIED
        except Rejected as exc:
            full.activity = _failed(exc.problem.message)
            if exc.problem.code == "blocked":
                full.identity = _failed(exc.problem.message)
                raise
            activity_error = exc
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
        if activity_error is not None:
            raise activity_error
        assert evidence.activity is not None
        for transfer in evidence.cash_transfers:
            if (
                transfer.account_id != evidence.activity.account_id
                or not transfer.transfer_id
                or transfer.occurred_at.utcoffset() is None
                or not start <= transfer.occurred_at.astimezone(BEIJING).date() <= end
                or transfer.occurred_at > self.clock.now()
                or not transfer.amount.is_finite()
                or transfer.amount <= 0
                or transfer.amount % Decimal("0.01")
            ):
                full.cash = _failed("现金转入证据无效或超出核对范围")
                raise AccountDifference({("cash", "", "")}, full.cash.reason or "现金转入证据无效")
        full.transfers = evidence.cash_transfers
        return evidence.activity, full.snapshot

    @staticmethod
    def _new_transfers(tx: Connection, transfers: tuple[CashTransferEvidence, ...]) -> tuple[CashTransferEvidence, ...]:
        adapter = TypeAdapter(CashTransferEvidence)
        fresh = []
        for transfer in transfers:
            row = tx.execute("SELECT evidence FROM wb_cash_transfer WHERE id=?", (transfer.transfer_id,)).fetchone()
            if row is None:
                tx.execute(
                    "INSERT INTO wb_cash_transfer VALUES(?,?)",
                    (transfer.transfer_id, adapter.dump_json(transfer).decode()),
                )
                fresh.append(transfer)
            elif adapter.validate_json(row[0]) != transfer:
                raise AccountDifference({("cash", "", "")}, "同一现金转入编号对应的证据不一致")
        return tuple(fresh)

    @staticmethod
    def _credit_transfer(tx: Connection, amount: Decimal) -> None:
        (cash,) = tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        tx.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(Decimal(cash) + amount),))
        tx.execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")

    @staticmethod
    def _known(tx: Connection, account_id: str) -> dict[ExternalOrderReference, Order]:
        origins = {oid: date.fromisoformat(day) for oid, day in tx.execute("SELECT id,day FROM ex_origin")}
        return {
            ExternalOrderReference(account_id, origins[o.order_id], o.external_order_id): o
            for o in ORDERS.select(tx)
            if o.external_order_id
        }

    def _reconcile_assets(self, tx: Connection, account: AccountSnapshot, *, disputed_cash: bool) -> None:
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
            if disputed_cash or tx.execute("SELECT 1 FROM wb_collection_blocker WHERE scope='cash'").fetchone():
                scopes.add(("cash", "", ""))
            raise AccountDifference(scopes, "账户持仓与成交账本有未解释差额")
