"""
单账户下各交易单元的资产与原单占用。管理命令开启短事务，执行侧参与者只使用传入的连接。
"""

import json
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from sqlite3 import Connection
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import MarketData
from contracts.execution import Plan, PlanResources
from contracts.ledger import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountResources,
    AccountSnapshot,
    CashSync,
    DifferenceCode,
    FeeRule,
    ProjectedAccountHolding,
    Reservation,
    Unit,
    UnitBlocker,
    UnitConfig,
    difference_blocker,
    submission_blockers,
)
from contracts.runtime import UnitOfWork
from management.workbench_forms import Allocation, AllocationView, Unassigned
from storage.account_state import resource_revision

from .book import BEIJING, ZERO
from .external import ExternalSettlement
from .settlement import CENT


def _json(value: object) -> str:
    return json.dumps(TypeAdapter(type(value)).dump_python(value, mode="json"), sort_keys=True, ensure_ascii=False)


def _check_config(config: UnitConfig) -> None:
    if not config.name.strip() or config.max_holdings < 1:
        raise Rejected(Problem("invalid", "单元名称或持股名额无效"))


class WorkbenchLedger(ExternalSettlement):
    """
    日历由组装方注入；构造时不访问数据库。
    管理命令直接写入，不保存请求收据：创建类重试至多多出可见的重复资源，
    归属确认按预览身份天然幂等。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        market: MarketData,
        clock: Clock,
        *,
        unit_references: Callable[[Connection, str], tuple[str, ...]] | None = None,
    ) -> None:
        self.uow = uow
        self.market = market
        self.clock = clock
        self.unit_references = unit_references
        self.reconcile_account: Callable[[], AccountReconciliation] | None = None
        self.require_account_allocation: Callable[[Connection, AccountReconciliation], None] | None = None

    def units(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        """
        按稳定顺序返回单元；空筛选表示账户内全部单元。
        """
        holdings = defaultdict(set)
        reserved = defaultdict(lambda: ZERO)
        blockers: defaultdict[str, list[UnitBlocker]] = defaultdict(list)
        for uid, code, market, security_code in tx.execute(
            "SELECT unit_id,reason_code,market,security_code FROM wb_difference ORDER BY reason_code,market,security_code"
        ):
            blockers[uid].append(difference_blocker(code, Security(market, security_code) if market else None))
        for lot in self.lots(tx, unit_ids):
            holdings[lot.position.unit_id].add(lot.position.security)
        for r in self.reservations(tx, unit_ids):
            if r.status == "active" and r.cash:
                holdings[r.position.unit_id].add(r.position.security)
                reserved[r.position.unit_id] += r.cash
        return tuple(
            Unit(
                uid,
                TypeAdapter(UnitConfig).validate_json(config),
                bool(archived),
                Decimal(cash),
                reserved[uid],
                len(holdings[uid]),
                tuple(blockers[uid]),
            )
            for uid, config, archived, cash in tx.execute("SELECT id,config,archived,cash FROM wb_unit ORDER BY rowid")
            if not unit_ids or uid in unit_ids
        )

    def get_unit(self, tx: Connection, unit_id: str) -> Unit:
        """
        读取单个稳定身份，不把未知单元作为空单元。
        """
        units = self.units(tx, (unit_id,))
        if not units:
            raise Rejected(Problem("not_found", "找不到交易单元"))
        return units[0]

    def create_unit(self, config: UnitConfig) -> Unit:
        """
        创建未分配资产的独立单元。
        """
        _check_config(config)
        with self.uow.write() as tx:
            uid = uuid4().hex
            tx.execute("INSERT INTO wb_unit VALUES(?,?,0,'0')", (uid, _json(config)))
            return self.get_unit(tx, uid)

    def edit_unit(self, unit_id: str, config: UnitConfig) -> Unit:
        """
        仅更新配置；新上限不能小于已占用的持股名额。
        """
        _check_config(config)
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            if unit.archived or config.max_holdings < unit.occupied_holding_quota:
                raise Rejected(Problem("blocked", "单元已归档或名额小于已有占用"))
            tx.execute("UPDATE wb_unit SET config=? WHERE id=?", (_json(config), unit_id))
            return self.get_unit(tx, unit_id)

    def archive_unit(self, unit_id: str) -> Unit:
        """
        在归档事务内核对资产、未决占用和有效引用，不删除历史；已归档单元重复归档保持不变。
        """
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            reasons = [b.message for b in unit.blockers]
            if unit.cash or unit.occupied_holding_quota or unit.reserved_cash:
                reasons.append("仍有资产或原单占用")
            if self.unit_references:
                reasons.extend(self.unit_references(tx, unit_id))
            if reasons:
                raise Rejected(Problem("blocked", "不能归档：" + "；".join(reasons)))
            tx.execute("UPDATE wb_unit SET archived=1 WHERE id=?", (unit_id,))
            return self.get_unit(tx, unit_id)

    def return_unit_cash(self, unit_id: str, amount: Decimal) -> Unit:
        """
        将单元内未预占现金转回未分配现金，不依赖完整现金核对通过。

        :param unit_id: 待转回现金的交易单元身份。
        :param amount: 转回金额，单位元，须大于零且精确到分。
        :return: 更新后的交易单元状态。
        :raises Rejected: 金额无效、单元已归档或超过单元未预占现金。
        """
        if not amount.is_finite() or amount <= ZERO:
            raise Rejected(Problem("invalid", "转回金额必须大于零"))
        if amount % CENT:
            raise Rejected(Problem("invalid", "转回金额须精确到分"))
        with self.uow.write() as tx:
            unit = self.get_unit(tx, unit_id)
            if unit.archived:
                raise Rejected(Problem("blocked", "单元已归档"))
            unreserved = max(ZERO, unit.cash - unit.reserved_cash)
            if amount > unreserved:
                raise Rejected(Problem("insufficient_assets", "转回金额不能超过单元未预占现金"))
            tx.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(unit.cash - amount), unit.unit_id))
            external = tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
            if external is not None:
                tx.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(Decimal(external[0]) + amount),))
            tx.execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")
            return self.get_unit(tx, unit_id)

    def _assets(self, tx: Connection, account: AccountSnapshot) -> tuple[Unassigned, dict[str, list[UnitBlocker]]]:
        cash, sellable = self._resources(tx, account)
        units = self.units(tx, ())
        owned_cash = sum((u.cash for u in units), ZERO)
        differences: defaultdict[str, list[UnitBlocker]] = defaultdict(list)
        cash_code: DifferenceCode | None = None
        if account.available_cash is None or account.frozen_cash is None:
            cash_code = "cash_unavailable"
        elif account.available_cash + account.frozen_cash < owned_cash:
            cash_code = "cash_deficit"
        if cash_code is not None:
            for u in units:
                if cash_code == "cash_unavailable" or u.cash:
                    differences[u.unit_id].append(difference_blocker(cash_code))
        cash = max(ZERO, cash - sum((u.cash - u.reserved_cash for u in units), ZERO))
        owned = Counter()
        owned_sellable = Counter()
        positions = self.positions(tx, (), as_of=account.received_at.astimezone(BEIJING).date())
        for p in positions:
            owned[p.position.security] += p.shares
            owned_sellable[p.position.security] += p.sellable_shares
        actual = {h.security: h.shares for h in account.holdings}
        for p in positions:
            s = p.position.security
            if actual.get(s, 0) < owned[s]:
                differences[p.position.unit_id].append(difference_blocker("holding_shortfall", s))
        holdings = tuple(
            AccountHolding(s, q - owned[s], min(q - owned[s], max(0, sellable[s] - owned_sellable[s])))
            for s, q in actual.items()
            if q > owned[s]
        )
        return Unassigned(
            account_snapshot_id=account.account_snapshot_id,
            snapshot_received_at=account.received_at,
            cash=cash if account.available_cash is not None else None,
            holdings=holdings,
            differences=tuple(sorted({b.message for blockers in differences.values() for b in blockers})),
        ), differences

    @staticmethod
    def _store_differences(tx: Connection, differences: dict[str, list[UnitBlocker]]) -> None:
        tx.execute("DELETE FROM wb_difference")
        tx.executemany(
            "INSERT OR IGNORE INTO wb_difference VALUES(?,?,?,?)",
            (
                (uid, b.code, b.security.market if b.security else "", b.security.code if b.security else "")
                for uid, blockers in differences.items()
                for b in blockers
            ),
        )

    def save_reconciled_account(self, tx: Connection, snapshot: AccountSnapshot) -> None:
        """
        在核对事务内保存实测快照和最新账本差异。
        """
        if snapshot.resource_revision != resource_revision(tx):
            raise Rejected(Problem("busy", "账户证据之后有资源变化，请重新读取"))
        _, differences = self._assets(tx, snapshot)
        latest = tx.execute("SELECT snapshot FROM wb_account ORDER BY rowid DESC LIMIT 1").fetchone()
        if latest and TypeAdapter(AccountSnapshot).validate_json(latest[0]).received_at > snapshot.received_at:
            raise Rejected(Problem("busy", "账户证据早于已核对的快照，请重新读取"))
        row = tx.execute("SELECT snapshot FROM wb_account WHERE id=?", (snapshot.account_snapshot_id,)).fetchone()
        if row and TypeAdapter(AccountSnapshot).validate_json(row[0]) != snapshot:
            raise Rejected(Problem("insufficient_evidence", "同一账户快照身份出现不同事实"))
        if not row:
            tx.execute("INSERT INTO wb_account VALUES(?,?)", (snapshot.account_snapshot_id, _json(snapshot)))
        self._store_differences(tx, differences)

    def latest_account(self) -> AccountSnapshot:
        """
        页面只读最近保存的证据，未采集时明确返回缺失，不触发终端。
        """
        with self.uow.read() as tx:
            account = self._latest_account(tx)
        if account is None:
            raise Rejected(Problem("read_failed", "尚无账户快照，请主动刷新"))
        return account

    def _latest_account(self, tx: Connection) -> AccountSnapshot | None:
        row = tx.execute("SELECT snapshot FROM wb_account ORDER BY rowid DESC LIMIT 1").fetchone()
        return TypeAdapter(AccountSnapshot).validate_json(row[0]) if row else None

    def plan_resources(self, tx: Connection, plan: Plan) -> PlanResources:
        """
        返回固定计划金额及当前单元和账户可用资源，注明推算依据和影响该计划的证据范围。
        """
        pos = plan.position
        unit = self.get_unit(tx, pos.unit_id)
        holding = next((p for p in self.positions(tx, (pos.unit_id,)) if p.position == pos), None)
        account = self.account_resources(tx)
        account_holding = next((h for h in account.holdings if h.security == pos.security), None)
        holdings_unknown = account.baseline is None or any(
            issue.scope in ("all", "holdings") for issue in account.issues
        )
        relevant = tuple(
            issue
            for issue in account.issues
            if issue.scope == "all"
            or (issue.scope == "cash" and plan.side == "buy")
            or (issue.scope == "holdings" and plan.side == "sell")
            or issue.security == pos.security
        )
        return PlanResources(
            plan.limit_price * plan.shares,
            max(ZERO, unit.cash - unit.reserved_cash),
            holding.sellable_shares if holding else 0,
            max(0, unit.config.max_holdings - unit.occupied_holding_quota),
            account.baseline,
            relevant,
            account.available_cash,
            None if holdings_unknown else account_holding.sellable_shares if account_holding else 0,
        )

    def latest_reconciliation(self) -> AccountReconciliation | None:
        """
        仅返回已保存的最近一次完整核对结果（含失败项）。
        """
        with self.uow.read() as tx:
            return self._latest_reconciliation(tx)

    def _latest_reconciliation(self, tx: Connection) -> AccountReconciliation | None:
        row = tx.execute("SELECT result FROM wb_reconciliation WHERE id=1").fetchone()
        return TypeAdapter(AccountReconciliation).validate_json(row[0]) if row else None

    def account_resources(self, tx: Connection) -> AccountResources:
        """
        在同一只读事务内从最近核对基准和本地预占推算账户资源。
        """
        return self._project_resources(tx, saved_basis=False)

    def _latest_cash_sync(self, tx: Connection) -> CashSync | None:
        row = tx.execute("SELECT body FROM wb_cash_sync ORDER BY id DESC LIMIT 1").fetchone()
        return TypeAdapter(CashSync).validate_json(row[0]) if row else None

    def _project_resources(
        self, tx: Connection, *, saved_basis: bool, exclude_order_id: str | None = None
    ) -> AccountResources:
        row = tx.execute(
            """SELECT body,snapshot,cash,holdings,reservations
               FROM wb_account_baseline JOIN wb_account ON wb_account.id=snapshot_id"""
        ).fetchone()
        issues = tuple(
            AccountResourceIssue(scope, Security(market, code) if scope == "security" else None, reason)
            for scope, market, code, reason in tx.execute(
                "SELECT scope,market,code,reason FROM wb_collection_blocker ORDER BY scope,market,code"
            )
        )
        cash_sync = self._latest_cash_sync(tx)
        if row is None:
            return AccountResources(
                None,
                None,
                (),
                issues or (AccountResourceIssue("all", None, "尚无账户核对基准"),),
                cash_sync,
            )
        baseline = TypeAdapter(AccountBaseline).validate_json(row[0])
        snapshot = TypeAdapter(AccountSnapshot).validate_json(row[1])
        today = self.clock.now().astimezone(BEIJING).date()
        basis_rows = [
            (market, code, TypeAdapter(AccountSnapshot).validate_json(evidence), cash, holdings, reservations)
            for market, code, evidence, cash, holdings, reservations in tx.execute(
                "SELECT market,code,snapshot,cash,holdings,reservations FROM wb_account_resource_basis ORDER BY code"
            )
        ]
        if baseline.covered_through != today:
            current = {
                market
                for market, _, evidence, *_ in basis_rows
                if evidence.received_at.astimezone(BEIJING).date() == today
            }
            missing = (
                ("all",)
                if not current
                else tuple(scope for market, scope in (("", "cash"), ("holdings", "holdings")) if market not in current)
            )
            issues += tuple(
                AccountResourceIssue(scope, None, "等待当日账户核对")
                for scope in missing
                if not any(issue.scope in ("all", scope) for issue in issues)
            )
        # 表单在证据待核实时继续显示保存的依据和差异；发送仍使用按故障范围遮蔽的值。
        scopes = set() if saved_basis else {issue.scope for issue in issues}
        blocked_securities = {issue.security for issue in issues if issue.security is not None and not saved_basis}
        covered_holdings = row[3]
        cash, holdings = self._account_book(tx, baseline.covered_through)
        active = tuple(r for r in self.reservations(tx, ()) if r.status == "active" and r.order_id != exclude_order_id)
        available, projected = self._project(
            snapshot, Decimal(row[2]), covered_holdings, row[4], cash, holdings, active
        )
        for market, code, evidence, cash_at_read, holdings_at_read, reservations_at_read in basis_rows:
            evidence_day = evidence.received_at.astimezone(BEIJING).date()
            current_cash, current_holdings = (
                (cash, holdings) if evidence_day == baseline.covered_through else self._account_book(tx, evidence_day)
            )
            scoped_cash, scoped_holdings = self._project(
                evidence,
                Decimal(cash_at_read),
                holdings_at_read,
                reservations_at_read,
                current_cash,
                current_holdings,
                active,
            )
            if market == "holdings":
                projected = scoped_holdings
            elif market:
                security = Security(market, code)
                projected.pop(security, None)
                if security in scoped_holdings:
                    projected[security] = scoped_holdings[security]
            else:
                available = scoped_cash
        for security in projected.keys() | blocked_securities:
            if security in blocked_securities or scopes & {"all", "holdings"}:
                projected[security] = ProjectedAccountHolding(security, None, None)
        return AccountResources(
            baseline,
            None if scopes & {"all", "cash"} else available,
            tuple(sorted(projected.values(), key=lambda h: (h.security.market, h.security.code))),
            issues,
            cash_sync,
        )

    @staticmethod
    def _project(
        snapshot: AccountSnapshot,
        cash_at_read: Decimal,
        holdings_at_read: str,
        reservations_at_read: str,
        cash: Decimal,
        holdings: dict[Security, AccountHolding],
        active: tuple[Reservation, ...],
    ) -> tuple[Decimal | None, dict[Security, ProjectedAccountHolding]]:
        covered_holdings = {
            h.security: h for h in TypeAdapter(tuple[AccountHolding, ...]).validate_json(holdings_at_read)
        }
        covered_reservations = {
            r.order_id: r for r in TypeAdapter(tuple[Reservation, ...]).validate_json(reservations_at_read)
        }
        # 实测已经扣除了对应的冻结；还原基准已匹配的部分，然后用原单当前余额统一扣减。
        freezes = {f.order_id: f for f in snapshot.order_freezes if f.order_id in covered_reservations}
        frozen_shares: Counter[Security] = Counter()
        for order_id, freeze in freezes.items():
            frozen_shares[covered_reservations[order_id].position.security] += freeze.shares
        available = snapshot.available_cash
        if available is not None:
            available += sum((f.cash for f in freezes.values()), ZERO) + cash - cash_at_read
        reserved_shares: Counter[Security] = Counter()
        for reservation in active:
            freeze = freezes.get(reservation.order_id)
            covered = covered_reservations.get(reservation.order_id)
            if available is not None:
                available -= reservation.cash + (max(ZERO, freeze.cash - covered.cash) if freeze and covered else ZERO)
            reserved_shares[reservation.position.security] += reservation.shares + (
                max(0, freeze.shares - covered.shares) if freeze and covered else 0
            )
        measured = {h.security: h for h in snapshot.holdings}
        projected = {}
        for security in measured.keys() | holdings.keys():
            actual = measured.get(security, AccountHolding(security, 0, 0))
            covered_holding = covered_holdings.get(security, AccountHolding(security, 0, 0))
            current = holdings.get(security, AccountHolding(security, 0, 0))
            shares = actual.shares + current.shares - covered_holding.shares
            sellable = actual.sellable_shares + frozen_shares[security] + current.sellable_shares
            sellable -= covered_holding.sellable_shares + reserved_shares[security]
            if shares > 0:
                projected[security] = ProjectedAccountHolding(security, shares, min(shares, max(0, sellable)))
        return (None if available is None else max(ZERO, available)), projected

    def _account_book(self, tx: Connection, day: date) -> tuple[Decimal, dict[Security, AccountHolding]]:
        cash = sum(
            (
                Decimal(row[0])
                for row in tx.execute("SELECT cash FROM wb_unit UNION ALL SELECT cash FROM wb_external_cash")
            ),
            ZERO,
        )
        shares: Counter[Security] = Counter()
        sellable: Counter[Security] = Counter()
        for market, code, bought, quantity in tx.execute(
            "SELECT market,code,bought,shares FROM wb_lot WHERE shares>0 UNION ALL "
            "SELECT market,code,bought,shares FROM wb_external_lot WHERE shares>0"
        ):
            security = Security(market, code)
            shares[security] += quantity
            if date.fromisoformat(bought) < day:
                sellable[security] += quantity
        return cash, {s: AccountHolding(s, total, sellable[s]) for s, total in shares.items()}

    def save_account_baseline(self, tx: Connection, baseline: AccountBaseline) -> None:
        """
        与本轮已覆盖活动、实测快照及最新账本一并提交推算基准。
        """
        # 固定本轮已包含的账本余额和未终结原单；后续累计差额由幂等账本求得，与成交到达顺序无关。
        cash, holdings = self._account_book(tx, baseline.covered_through)
        active = tuple(r for r in self.reservations(tx, ()) if r.status == "active")
        tx.execute(
            """INSERT INTO wb_account_baseline VALUES(1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
               body=excluded.body,snapshot_id=excluded.snapshot_id,cash=excluded.cash,
               holdings=excluded.holdings,reservations=excluded.reservations""",
            (_json(baseline), baseline.account_snapshot_id, str(cash), _json(tuple(holdings.values())), _json(active)),
        )
        tx.execute("DELETE FROM wb_account_resource_basis")

    def basis_matches(self, tx: Connection, snapshot_id: str) -> bool:
        """
        在调用方事务内核验指定实测快照仍对应当前推算基准。
        """
        return tx.execute("SELECT snapshot_id FROM wb_account_baseline WHERE id=1").fetchone() == (snapshot_id,)

    def cash_shortfall(self, tx: Connection, account: AccountSnapshot) -> tuple[Decimal, Decimal] | None:
        """
        检查实测总现金是否少于已归属单元现金合计；存在亏空时返回 (实测总现金, 已归属单元现金合计)。
        """
        if account.available_cash is None or account.frozen_cash is None:
            return None
        measured_total = account.available_cash + account.frozen_cash
        owned_cash = sum((Decimal(row[0]) for row in tx.execute("SELECT cash FROM wb_unit")), ZERO)
        return (measured_total, owned_cash) if measured_total < owned_cash else None

    def sync_unassigned_cash(
        self,
        tx: Connection,
        account: AccountSnapshot,
        synced_at: datetime,
        *,
        previous_unassigned: Decimal | None = None,
        delta_override: Decimal | None = None,
        record_zero: bool = True,
    ) -> CashSync | None:
        """
        以实测总现金同步未分配现金，不修改任何交易单元现金；实测少于已归属单元现金合计或尚未建基准时返回空。

        :param tx: 调用方核对写事务连接。
        :param account: 已核验可用与冻结金额的账户快照。
        :param synced_at: 本次同步完成时间。
        :param previous_unassigned: 存在本轮人工成交预同步时传入同步前的未分配现金。
        :param delta_override: 存在本轮人工成交预同步时传入区间现金同步差额。
        :param record_zero: 差额为零时是否写入同步记录；局部现金核对传 False 以避免覆盖未查看的大额差额记录。
        :return: 已完成的现金同步记录；现金亏空、缺失现金证据或未建基准时返回 None。
        """
        if account.available_cash is None or account.frozen_cash is None:
            return None
        row = tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if row is None:
            return None
        measured_total = account.available_cash + account.frozen_cash
        owned_cash = sum((Decimal(r[0]) for r in tx.execute("SELECT cash FROM wb_unit")), ZERO)
        if measured_total < owned_cash:
            return None
        current_unassigned = Decimal(row[0])
        new_unassigned = measured_total - owned_cash
        prev = current_unassigned if previous_unassigned is None else previous_unassigned
        delta = (new_unassigned - current_unassigned) if delta_override is None else delta_override
        if new_unassigned != current_unassigned:
            tx.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(new_unassigned),))
            tx.execute("UPDATE wb_account_revision SET value=value+1 WHERE id=1")
        sync = CashSync(prev, measured_total, new_unassigned, delta, account.account_snapshot_id, synced_at)
        if record_zero or delta != ZERO:
            tx.execute("INSERT INTO wb_cash_sync(body) VALUES(?)", (_json(sync),))
        return sync

    def account_totals_match(self, tx: Connection, account: AccountSnapshot) -> tuple[bool, set[Security]]:
        """
        核对实测总现金是否覆盖已归属单元现金合计，以及持仓总股数是否与成交账本逐股相等。
        调用方按独立读取状态决定是否使用对应结果；可卖量使用实测值。
        """
        _, holdings = self._account_book(tx, account.received_at.astimezone(BEIJING).date())
        expected = {security: holding.shares for security, holding in holdings.items()}
        actual = {holding.security: holding.shares for holding in account.holdings}
        matches = (
            account.available_cash is not None
            and account.frozen_cash is not None
            and self.cash_shortfall(tx, account) is None
        )
        return matches, {
            security
            for security in expected.keys() | actual.keys()
            if expected.get(security, 0) != actual.get(security, 0)
        }

    def unconfirmed_holdings(self, tx: Connection, account: AccountSnapshot) -> set[Security]:
        """
        全量归属无法提交时，找出新持仓总量不符或可卖量低于当前推算的证券。
        比较可卖量时统一扣除本地仍在途的预占。
        """
        _, mismatched = self.account_totals_match(tx, account)
        day = account.received_at.astimezone(BEIJING).date()
        cash, holdings = self._account_book(tx, day)
        reservations = tuple(r for r in self.reservations(tx, ()) if r.status == "active")
        _, measured = self._project(
            account, cash, _json(tuple(holdings.values())), _json(reservations), cash, holdings, reservations
        )
        previous = self._project_resources(tx, saved_basis=True)
        mismatched.update(
            holding.security
            for holding in previous.holdings
            if holding.sellable_shares
            and (
                holding.security not in measured
                or (measured[holding.security].sellable_shares or 0) < holding.sellable_shares
            )
        )
        return mismatched

    def save_resource_basis(self, tx: Connection, account: AccountSnapshot, security: Security | None) -> bool:
        """
        核对所需资产并固定局部推算依据；现金范围以实测同步未分配现金，现金亏空或证券总股数不符时不保存。
        """
        day = account.received_at.astimezone(BEIJING).date()
        if security is None:
            assert account.available_cash is not None and account.frozen_cash is not None
            if self.sync_unassigned_cash(tx, account, self.clock.now(), record_zero=False) is None:
                return False
            cash, holdings = self._account_book(tx, day)
        else:
            cash, holdings = self._account_book(tx, day)
            expected = holdings.get(security, AccountHolding(security, 0, 0))
            measured = next((h for h in account.holdings if h.security == security), AccountHolding(security, 0, 0))
            if measured.shares != expected.shares:
                return False
            holdings = {security: expected}
        market, code = (security.market, security.code) if security else ("", "")
        self._store_resource_basis(tx, market, code, account, cash, holdings)
        return True

    def save_partial_resource_basis(
        self, tx: Connection, account: AccountSnapshot, *, cash_verified: bool, holdings_observed: bool
    ) -> None:
        """
        更新有效的局部推算依据；有差额的证券由同一核对事务中的阻断记录遮蔽。
        """
        cash, holdings = self._account_book(tx, account.received_at.astimezone(BEIJING).date())
        if cash_verified:
            self._store_resource_basis(tx, "", "", account, cash, {})
        if holdings_observed:
            tx.execute("DELETE FROM wb_account_resource_basis WHERE market != ''")
            self._store_resource_basis(tx, "holdings", "", account, cash, holdings)

    def _store_resource_basis(
        self,
        tx: Connection,
        market: str,
        code: str,
        account: AccountSnapshot,
        cash: Decimal,
        holdings: dict[Security, AccountHolding],
    ) -> None:
        active = tuple(r for r in self.reservations(tx, ()) if r.status == "active")
        tx.execute(
            """INSERT OR REPLACE INTO wb_account_resource_basis VALUES (?,?,?,?,?,?)""",
            (market, code, _json(account), str(cash), _json(tuple(holdings.values())), _json(active)),
        )

    def latest_unassigned(self) -> Unassigned:
        """
        在同一事务内读取未分配归属和已核对的账户资源，保留差异提示。
        """
        with self.uow.read() as tx:
            return self._saved_unassigned(tx)

    def _saved_unassigned(self, tx: Connection) -> Unassigned:
        account = self._project_resources(tx, saved_basis=True)
        if account.baseline is None:
            snapshot = self._latest_account(tx)
            if snapshot is None:
                raise Rejected(Problem("read_failed", "尚无账户快照，请主动刷新"))
            return self._assets(tx, snapshot)[0]
        units = self.units(tx, ())
        unit_cash = sum((unit.cash - unit.reserved_cash for unit in units), ZERO)
        cash = None if account.available_cash is None else max(ZERO, account.available_cash - unit_cash)
        owned: Counter[Security] = Counter()
        sellable: Counter[Security] = Counter()
        for position in self.positions(tx, (), as_of=account.baseline.covered_through):
            owned[position.position.security] += position.shares
            sellable[position.position.security] += position.sellable_shares
        holdings = []
        for holding in account.holdings:
            security = holding.security
            assert holding.shares is not None and holding.sellable_shares is not None
            if holding.shares > owned[security]:
                remaining = holding.shares - owned[security]
                holdings.append(
                    AccountHolding(
                        security, remaining, min(remaining, max(0, holding.sellable_shares - sellable[security]))
                    )
                )
        differences = {blocker.message for unit in units for blocker in unit.blockers}
        differences.update(issue.reason for issue in account.issues)
        return Unassigned(
            account_snapshot_id=account.baseline.account_snapshot_id,
            snapshot_received_at=account.baseline.snapshot_received_at,
            cash=cash,
            holdings=tuple(holdings),
            differences=tuple(sorted(differences)),
        )

    def _check_allocation(self, tx: Connection, assets: Unassigned, request: Allocation, *, day: date) -> None:
        unit = self.get_unit(tx, request.unit_id)
        if unit.archived:
            raise Rejected(Problem("blocked", "单元已归档"))
        if not request.cash and not request.lots:
            raise Rejected(Problem("invalid", "归属必须指定现金或批次"))
        active = [r for r in self.reservations(tx, ()) if r.status == "active"]
        # 终端余额和持仓可能先于本地成交回报。未核清卖单收入或同股买入份额，不能作为他人的期初资产。
        requested = {lot.security for lot in request.lots}
        if any((request.cash and r.shares) or (r.cash and r.position.security in requested) for r in active):
            raise Rejected(Problem("blocked", "该资产可能含未入账成交，请先核对在途原单"))
        if request.cash:
            if assets.cash is None:
                raise Rejected(Problem("read_failed", "归属等待有效现金证据"))
            if request.cash > assets.cash:
                raise Rejected(Problem("insufficient_assets", "未分配现金不足"))
        holdings = {h.security: h for h in assets.holdings}
        occupied = {lot.position.security for lot in self.lots(tx, (unit.unit_id,))}
        inflight = {r.position.security for r in active if r.position.unit_id == unit.unit_id}
        shares = Counter()
        mature = Counter()
        basis_day = assets.snapshot_received_at.astimezone(BEIJING).date()
        for lot in request.lots:
            if (
                market_for(lot.security.code) != lot.security.market
                or lot.amount <= 0
                or lot.fee < 0
                or lot.bought > day
                or self.market.trading_day(lot.bought) != "open"
            ):
                raise Rejected(Problem("invalid", "批次证券、金额、费用或买入日无效"))
            shares[lot.security] += lot.shares
            if lot.bought < basis_day:
                mature[lot.security] += lot.shares
        if inflight.intersection(shares) or len(occupied | inflight | shares.keys()) > unit.config.max_holdings:
            raise Rejected(Problem("blocked", "归属与原单占用或持股名额冲突"))
        for security, q in shares.items():
            h = holdings.get(security)
            if (
                h is None
                or q > h.shares
                or mature[security] > h.sellable_shares
                or q - mature[security] > h.shares - h.sellable_shares
            ):
                raise Rejected(Problem("insufficient_assets", "拟归属批次与未分配持仓或可卖量不符"))

    def preview_allocation(self, request: Allocation) -> AllocationView:
        """
        按本地保存的归属和占用固定预览内容与依据，不采集或预占资产。
        """
        with self.uow.write() as tx:
            assets = self._saved_unassigned(tx)
            self._check_allocation(tx, assets, request, day=self.clock.now().astimezone(BEIJING).date())
            allocation = request.model_copy(update={"account_snapshot_id": assets.account_snapshot_id})
            result = AllocationView(
                allocation_id=uuid4().hex,
                allocation=allocation,
                snapshot_received_at=assets.snapshot_received_at,
                status="preview",
            )
            tx.execute(
                "INSERT INTO wb_allocation VALUES(?,?,?,NULL)",
                (result.allocation_id, allocation.model_dump_json(), result.status),
            )
            return result

    def _allocation(self, tx: Connection, aid: str) -> AllocationView:
        row = tx.execute(
            "SELECT body,status,snapshot FROM wb_allocation JOIN wb_account "
            "ON wb_account.id=json_extract(wb_allocation.body,'$.account_snapshot_id') WHERE wb_allocation.id=?",
            (aid,),
        ).fetchone()
        if not row:
            raise Rejected(Problem("not_found", "找不到归属预览"))
        return AllocationView(
            allocation_id=aid,
            allocation=Allocation.model_validate_json(row[0]),
            snapshot_received_at=TypeAdapter(AccountSnapshot).validate_json(row[2]).received_at,
            status=row[1],
        )

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
        """
        完整核对后在写锁内重验最新的归属和占用；同一预览重复确认只分配一次。
        """
        with self.uow.read() as tx:
            view = self._allocation(tx, allocation_id)
        if view.status == "confirmed":
            return view
        if self.reconcile_account is None or self.require_account_allocation is None:
            raise Rejected(Problem("unsupported", "工作台未装配完整账户核对"))
        result = self.reconcile_account()
        with self.uow.write() as tx:
            view = self._allocation(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self.require_account_allocation(tx, result)
            fresh = result.snapshot
            assert fresh is not None
            today = self.clock.now().astimezone(BEIJING).date()
            request = view.allocation
            self._check_allocation(tx, self._saved_unassigned(tx), request, day=today)
            unit = self.get_unit(tx, request.unit_id)
            tx.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(unit.cash + request.cash), unit.unit_id))
            for lot in request.lots:
                tx.execute(
                    "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,NULL)",
                    (
                        uuid4().hex,
                        unit.unit_id,
                        lot.security.market,
                        lot.security.code,
                        lot.bought.isoformat(),
                        lot.shares,
                        str(lot.amount),
                        str(lot.fee),
                    ),
                )
            self._consume_unassigned(tx, request, today)
            tx.execute(
                "UPDATE wb_allocation SET status='confirmed',confirmed_snapshot=? WHERE id=?",
                (fresh.account_snapshot_id, allocation_id),
            )
            return self._allocation(tx, allocation_id)

    def _consume_unassigned(self, tx: Connection, request: Allocation, day: date) -> None:
        row = tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
        if row is None:
            raise Rejected(Problem("read_failed", "归属未确认：缺少已核对的未分配资产账本"))
        remaining_cash = Decimal(row[0]) - request.cash
        if remaining_cash < 0:
            raise Rejected(Problem("insufficient_assets", "未分配现金不足"))
        tx.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(remaining_cash),))
        for lot in request.lots:
            remaining = lot.shares
            rows = tx.execute(
                "SELECT id,shares FROM wb_external_lot WHERE market=? AND code=? AND (bought<?)=? "
                "AND shares>0 ORDER BY bought,rowid",
                (lot.security.market, lot.security.code, day.isoformat(), int(lot.bought < day)),
            ).fetchall()
            for lid, quantity in rows:
                take = min(remaining, quantity)
                tx.execute("UPDATE wb_external_lot SET shares=shares-? WHERE id=?", (take, lid))
                remaining -= take
                if remaining == 0:
                    break
            if remaining:
                raise Rejected(Problem("insufficient_assets", "未分配持仓或可卖量已变化"))

    def fee_rule(self, tx: Connection) -> FeeRule:
        """
        读取用户明确设置的费用规则；新库尚未设置时不能按零费用规划。
        """
        row = tx.execute("SELECT rule FROM wb_fee_rule WHERE id=1").fetchone()
        if row is None:
            raise Rejected(Problem("missing_input", "尚未配置账户费用规则"))
        return TypeAdapter(FeeRule).validate_json(row[0])

    def set_fee_rule(self, rule: FeeRule) -> FeeRule:
        """
        保存后续计划用的账户规则，不改写已有计划或原单。非负约束由 FeeRule 字段在接口边界校验。
        """
        with self.uow.write() as tx:
            tx.execute(
                "INSERT INTO wb_fee_rule VALUES(1,?) ON CONFLICT(id) DO UPDATE SET rule=excluded.rule", (_json(rule),)
            )
        return rule

    def reserve(self, tx: Connection, order_id: str, plan: Plan, account: AccountResources) -> Reservation:
        """
        在发送方事务中按最新账本重验资产约束，再按本地原单身份预占，不自行提交。
        计划的价格、数量、证券和预估费用已在规划时固定，调用方保证同一计划只预占一次。
        """
        pos = plan.position
        key = pos.unit_id
        cash, shares = self._check_submission(tx, plan, account)
        rid = uuid4().hex
        tx.execute(
            "INSERT INTO wb_reservation VALUES(?,?,?,?,?,?,?,?,?,'active')",
            (rid, order_id, plan.plan_id, _json(plan), key, pos.security.market, pos.security.code, str(cash), shares),
        )
        return Reservation(rid, order_id, pos, cash, shares, "active")

    def check_reserved_submission(self, tx: Connection, order_id: str, plan: Plan) -> AccountResources:
        """
        复查已预占的固定计划。其他原单的占用仍须扣除，本原单占用须与原计划相符。
        """
        account = self._project_resources(tx, saved_basis=False, exclude_order_id=order_id)
        cash, shares = self._check_submission(tx, plan, account, order_id=order_id)
        reserved = tx.execute(
            "SELECT cash,shares FROM wb_reservation WHERE order_id=? AND plan_id=? AND status='active'",
            (order_id, plan.plan_id),
        ).fetchone()
        if not reserved or (Decimal(reserved[0]), reserved[1]) != (cash, shares):
            raise Rejected(Problem("blocked", "原单的固定资源预占已变化"))
        return account

    def _check_submission(
        self,
        tx: Connection,
        plan: Plan,
        account: AccountResources,
        *,
        order_id: str | None = None,
    ) -> tuple[Decimal, int]:
        pos, side = plan.position, plan.side
        key = pos.unit_id
        amount = plan.limit_price * plan.shares
        unit = self.get_unit(tx, key)
        blockers = submission_blockers(unit.blockers, side, pos.security)
        if unit.archived or blockers:
            raise Rejected(Problem("blocked", "单元已归档或存在待核对差异"))
        rs = [r for r in self.reservations(tx, ()) if r.status == "active" and r.position.security == pos.security]
        own = next((r for r in rs if r.order_id == order_id), None)
        rs = [r for r in rs if r.order_id != order_id]
        if any((r.shares > 0) == (side == "buy") for r in rs):
            raise Rejected(Problem("blocked", "同一账户同股存在反向原单占用"))
        holding = next((p for p in self.positions(tx, (key,)) if p.position == pos), None)
        cash, shares = ZERO, 0
        if side == "buy":
            quota = unit.occupied_holding_quota - bool(own and own.cash)
            if holding or any(r.position == pos for r in rs) or quota >= unit.config.max_holdings:
                raise Rejected(Problem("blocked", "不得加仓或超过单元持股名额"))
            cash = amount + plan.estimated_fee
            available_cash = account.available_cash
            if available_cash is None:
                raise Rejected(Problem("read_failed", "买入等待有效现金证据"))
            if min(unit.cash - unit.reserved_cash + (own.cash if own else ZERO), available_cash) < cash:
                raise Rejected(Problem("insufficient_assets", "单元或账户可用现金不足"))
        else:
            shares = plan.shares
            available_shares = next((h.sellable_shares for h in account.holdings if h.security == pos.security), 0)
            if available_shares is None:
                raise Rejected(Problem("read_failed", "卖出等待有效证券证据"))
            if not holding or min(holding.sellable_shares + (own.shares if own else 0), available_shares) < shares:
                raise Rejected(Problem("insufficient_assets", "原单元或账户可卖量不足"))
        return cash, shares
