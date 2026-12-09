"""
单账户下各交易单元的资产与原单占用。管理命令开启短事务，执行侧与账户侧参与者显式共享传入的受限事务句柄。
"""

from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from contracts.common import Clock, PositionKey, Problem, Rejected, Security, market_for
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
    Lot,
    ProjectedAccountHolding,
    Reservation,
    Unit,
    UnitBlocker,
    UnitConfig,
    difference_blocker,
    submission_blockers,
)
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from management.forms import Allocation, AllocationView, Unassigned
from storage._legacy_bridge import LegacyAccountBridge
from storage.account_state import bump_resource_revision, resource_revision
from storage.portfolio import ExternalLotDeduction, PortfolioStore

from .book import BEIJING, ZERO
from .external import ExternalSettlement
from .settlement import CENT


def _check_config(config: UnitConfig) -> None:
    if not config.name.strip() or config.max_holdings < 1:
        raise Rejected(Problem("invalid", "单元名称或持股名额无效"))


class WorkbenchLedger(ExternalSettlement):
    """
    日历与类型化账本存储由组装方注入；构造时不访问数据库。
    管理命令直接写入，不保存请求收据：创建类重试至多多出可见的重复资源，
    归属确认按预览身份天然幂等。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        market: MarketData,
        clock: Clock,
        *,
        store: PortfolioStore | None = None,
        unit_references: Callable[[ReadTx, str], tuple[str, ...]] | None = None,
        account_bridge: LegacyAccountBridge | None = None,
    ) -> None:
        self.uow = uow
        self.market = market
        self.clock = clock
        self.store = store or PortfolioStore()
        self.unit_references = unit_references
        self._account_bridge = account_bridge or LegacyAccountBridge()
        self.reconcile_account: Callable[[], AccountReconciliation] | None = None
        self.require_account_allocation: Callable[[ReadTx, AccountReconciliation], None] | None = None

    def units(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]:
        """
        按稳定顺序返回单元；空筛选表示账户内全部单元。
        """
        holdings: defaultdict[str, set[Security]] = defaultdict(set)
        reserved: defaultdict[str, Decimal] = defaultdict(lambda: ZERO)
        blockers = self.store.list_unit_differences(tx)
        for lot in self.lots(tx, unit_ids):
            holdings[lot.position.unit_id].add(lot.position.security)
        for r in self.reservations(tx, unit_ids):
            if r.status == "active" and r.cash:
                holdings[r.position.unit_id].add(r.position.security)
                reserved[r.position.unit_id] += r.cash
        return tuple(
            Unit(
                record.unit_id,
                record.config,
                record.archived,
                record.cash,
                reserved[record.unit_id],
                len(holdings[record.unit_id]),
                blockers.get(record.unit_id, ()),
            )
            for record in self.store.list_units(tx, unit_ids)
        )

    def get_unit(self, tx: ReadTx, unit_id: str) -> Unit:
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
            self.store.create_unit(tx, uid, config)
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
            self.store.update_unit_config(tx, unit_id, config)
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
            self.store.archive_unit(tx, unit_id)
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
            self.store.return_unit_cash(tx, unit.unit_id, unit.cash - amount, amount)
            bump_resource_revision(tx)
            return self.get_unit(tx, unit_id)

    def _assets(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Unassigned, dict[str, list[UnitBlocker]]]:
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
        owned: Counter[Security] = Counter()
        owned_sellable: Counter[Security] = Counter()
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

    def replace_unit_differences(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        """
        在同一写事务内按已采集账户快照重新计算并替换各交易单元的账本差异阻断，供账户核对模块调用。

        :param tx: 调用方提供的活动写事务句柄。
        :param snapshot: 已校验的实测账户快照。
        """
        _, differences = self._assets(tx, snapshot)
        self.store.replace_unit_differences(tx, differences)

    def save_reconciled_account(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        """
        在核对事务内保存实测快照和最新账本差异（账户快照存储将在 #228 迁入账户核对模块）。
        """
        if snapshot.resource_revision != resource_revision(tx):
            raise Rejected(Problem("busy", "账户证据之后有资源变化，请重新读取"))
        _, differences = self._assets(tx, snapshot)
        latest = self._account_bridge.latest_account(tx)
        if latest and latest.received_at > snapshot.received_at:
            raise Rejected(Problem("busy", "账户证据早于已核对的快照，请重新读取"))
        existing = self._account_bridge.get_account(tx, snapshot.account_snapshot_id)
        if existing is not None and existing != snapshot:
            raise Rejected(Problem("insufficient_evidence", "同一账户快照身份出现不同事实"))
        if existing is None:
            self._account_bridge.insert_account(tx, snapshot)
        self.store.replace_unit_differences(tx, differences)

    def latest_account(self) -> AccountSnapshot:
        """
        页面只读最近保存的证据，未采集时明确返回缺失，不触发终端。
        """
        with self.uow.read() as tx:
            account = self._latest_account(tx)
        if account is None:
            raise Rejected(Problem("read_failed", "尚无账户快照，请主动刷新"))
        return account

    def _latest_account(self, tx: ReadTx) -> AccountSnapshot | None:
        return self._account_bridge.latest_account(tx)

    def plan_resources(self, tx: ReadTx, plan: Plan) -> PlanResources:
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

    def _latest_reconciliation(self, tx: ReadTx) -> AccountReconciliation | None:
        return self._account_bridge.latest_reconciliation(tx)

    def account_resources(self, tx: ReadTx) -> AccountResources:
        """
        在同一只读事务内从最近核对基准和本地预占推算账户资源。
        """
        return self._project_resources(tx, saved_basis=False)

    def latest_cash_sync(self, tx: ReadTx) -> CashSync | None:
        """
        在同一只读或写事务内读取最近一次未分配现金同步记录，供账户资源推算复用。

        :param tx: 调用方提供的活动事务句柄。
        :return: 最近的 CashSync 记录；尚未执行同步时为 None。
        """
        return self.store.latest_cash_sync(tx)

    def account_book(self, tx: ReadTx, day: date) -> tuple[Decimal, dict[Security, AccountHolding]]:
        """
        在同一事务内返回账本现金总额（单元加未分配，元）及按指定北京时间日期区分可卖量的逐股持仓。

        :param tx: 调用方提供的活动事务句柄。
        :param day: 判断批次是否成熟可卖的北京时间日期（买入日早于该日计为可卖）。
        :return: (账本总现金元, 证券到 AccountHolding 的映射)。
        """
        return self.store.account_book(tx, day)

    def _project_resources(
        self, tx: ReadTx, *, saved_basis: bool, exclude_order_id: str | None = None
    ) -> AccountResources:
        record = self._account_bridge.get_account_baseline(tx)
        issues = self._account_bridge.list_collection_blockers(tx)
        cash_sync = self.latest_cash_sync(tx)
        if record is None:
            return AccountResources(
                None,
                None,
                (),
                issues or (AccountResourceIssue("all", None, "尚无账户核对基准"),),
                cash_sync,
            )
        baseline = record.baseline
        snapshot = record.snapshot
        today = self.clock.now().astimezone(BEIJING).date()
        if baseline.covered_through != today and not any(issue.scope == "all" for issue in issues):
            issues += (AccountResourceIssue("all", None, "等待当日账户核对"),)
        scopes = set() if saved_basis else {issue.scope for issue in issues}
        blocked_securities = {issue.security for issue in issues if issue.security is not None and not saved_basis}
        cash, holdings = self.account_book(tx, baseline.covered_through)
        active = self.active_reservations(tx, exclude_order_id=exclude_order_id)
        available, projected = self._project(
            snapshot,
            record.cash_at_read,
            record.holdings_at_read,
            record.reservations_at_read,
            cash,
            holdings,
            active,
        )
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
        holdings_at_read: tuple[AccountHolding, ...],
        reservations_at_read: tuple[Reservation, ...],
        cash: Decimal,
        holdings: dict[Security, AccountHolding],
        active: tuple[Reservation, ...],
    ) -> tuple[Decimal | None, dict[Security, ProjectedAccountHolding]]:
        covered_holdings = {h.security: h for h in holdings_at_read}
        covered_reservations = {r.order_id: r for r in reservations_at_read}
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

    def save_account_baseline(self, tx: WriteTx, baseline: AccountBaseline) -> None:
        """
        与本轮已覆盖活动、实测快照及最新账本一并提交推算基准（将在 #228 迁入账户核对模块）。
        """
        # 固定本轮已包含的账本余额和未终结原单；后续累计差额由幂等账本求得，与成交到达顺序无关。
        cash, holdings = self.account_book(tx, baseline.covered_through)
        active = self.active_reservations(tx)
        self._account_bridge.save_account_baseline(tx, baseline, cash, tuple(holdings.values()), active)

    def basis_matches(self, tx: ReadTx, snapshot_id: str) -> bool:
        """
        在调用方事务内核验指定实测快照仍对应当前推算基准（将在 #228 迁入账户核对模块）。
        """
        return self._account_bridge.baseline_snapshot_id(tx) == snapshot_id

    def cash_shortfall(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Decimal, Decimal] | None:
        """
        检查实测总现金是否少于已归属单元现金合计；存在亏空时返回 (实测总现金, 已归属单元现金合计)。
        """
        if account.available_cash is None or account.frozen_cash is None:
            return None
        measured_total = account.available_cash + account.frozen_cash
        owned_cash = self.store.total_unit_cash(tx)
        return (measured_total, owned_cash) if measured_total < owned_cash else None

    def sync_unassigned_cash(
        self,
        tx: WriteTx,
        account: AccountSnapshot,
        synced_at: datetime,
        *,
        previous_unassigned: Decimal | None = None,
        delta_override: Decimal | None = None,
        record_zero: bool = True,
    ) -> CashSync | None:
        """
        以实测总现金同步未分配现金，不修改任何交易单元现金；实测少于已归属单元现金合计或尚未建基准时返回空。

        :param tx: 调用方核对写事务句柄。
        :param account: 已核验可用与冻结金额的账户快照。
        :param synced_at: 本次同步完成时间。
        :param previous_unassigned: 存在本轮人工成交预同步时传入同步前的未分配现金。
        :param delta_override: 存在本轮人工成交预同步时传入区间现金同步差额。
        :param record_zero: 差额为零时是否写入同步记录；局部现金核对传 False 以避免覆盖未查看的大额差额记录。
        :return: 已完成的现金同步记录；现金亏空、缺失现金证据或未建基准时返回 None。
        """
        if account.available_cash is None or account.frozen_cash is None:
            return None
        current_unassigned = self.store.get_external_cash(tx)
        if current_unassigned is None:
            return None
        measured_total = account.available_cash + account.frozen_cash
        owned_cash = self.store.total_unit_cash(tx)
        if measured_total < owned_cash:
            return None
        new_unassigned = measured_total - owned_cash
        prev = current_unassigned if previous_unassigned is None else previous_unassigned
        delta = (new_unassigned - current_unassigned) if delta_override is None else delta_override
        if new_unassigned != current_unassigned:
            self.store.set_external_cash(tx, new_unassigned)
            bump_resource_revision(tx)
        sync = CashSync(prev, measured_total, new_unassigned, delta, account.account_snapshot_id, synced_at)
        if record_zero or delta != ZERO:
            self.store.record_cash_sync(tx, sync)
        return sync

    def account_totals_match(self, tx: ReadTx, account: AccountSnapshot) -> tuple[bool, set[Security]]:
        """
        核对实测总现金是否覆盖已归属单元现金合计，以及持仓总股数是否与成交账本逐股相等。
        调用方按独立读取状态决定是否使用对应结果；可卖量使用实测值。
        """
        _, holdings = self.account_book(tx, account.received_at.astimezone(BEIJING).date())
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

    def unconfirmed_holdings(self, tx: ReadTx, account: AccountSnapshot) -> set[Security]:
        """
        全量归属无法提交时，找出新持仓总量不符或可卖量低于当前推算的证券。
        比较可卖量时统一扣除本地仍在途的预占。
        """
        _, mismatched = self.account_totals_match(tx, account)
        day = account.received_at.astimezone(BEIJING).date()
        cash, holdings = self.account_book(tx, day)
        reservations = self.active_reservations(tx)
        _, measured = self._project(account, cash, tuple(holdings.values()), reservations, cash, holdings, reservations)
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

    def latest_unassigned(self) -> Unassigned:
        """
        在同一事务内读取未分配归属和已核对的账户资源，保留差异提示。
        """
        with self.uow.read() as tx:
            return self._saved_unassigned(tx)

    def _saved_unassigned(self, tx: ReadTx) -> Unassigned:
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

    def _check_allocation(self, tx: ReadTx, assets: Unassigned, request: Allocation, *, day: date) -> None:
        unit = self.get_unit(tx, request.unit_id)
        if unit.archived:
            raise Rejected(Problem("blocked", "单元已归档"))
        if not request.cash and not request.lots:
            raise Rejected(Problem("invalid", "归属必须指定现金或批次"))
        active = self.active_reservations(tx)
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
        shares: Counter[Security] = Counter()
        mature: Counter[Security] = Counter()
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
            self.store.create_allocation_preview(tx, result)
            return result

    def _allocation(self, tx: ReadTx, aid: str) -> AllocationView:
        view = self.store.get_allocation(tx, aid)
        if view is None:
            raise Rejected(Problem("not_found", "找不到归属预览"))
        return view

    def commit_allocation(
        self,
        tx: WriteTx,
        allocation_id: str,
        assets: Unassigned,
        confirmed_snapshot_id: str,
        *,
        day: date,
    ) -> AllocationView:
        """
        在调用方写事务内重验资产归属约束并原子落盘；同一预览已确认时幂等返回。

        :param tx: 调用方提供的活动写事务句柄。
        :param allocation_id: 待确认的归属预览身份。
        :param assets: 当前同一事务内已核对的未分配资产视图。
        :param confirmed_snapshot_id: 确认所依据的账户快照身份。
        :param day: 北京时间当日日期。
        :return: 确认后的 AllocationView。
        """
        view = self._allocation(tx, allocation_id)
        if view.status == "confirmed":
            return view
        request = view.allocation
        self._check_allocation(tx, assets, request, day=day)
        unit = self.get_unit(tx, request.unit_id)
        new_external_cash, external_lot_deductions = self._plan_unassigned_consumption(tx, request, day)
        new_lots = tuple(
            Lot(
                uuid4().hex,
                PositionKey(unit.unit_id, lot.security),
                lot.bought,
                lot.shares,
                lot.amount,
                lot.fee,
                None,
            )
            for lot in request.lots
        )
        self.store.apply_allocation_confirmation(
            tx,
            allocation_id=allocation_id,
            confirmed_snapshot_id=confirmed_snapshot_id,
            unit_id=unit.unit_id,
            new_unit_cash=unit.cash + request.cash,
            new_lots=new_lots,
            new_external_cash=new_external_cash,
            external_lot_deductions=external_lot_deductions,
        )
        return self._allocation(tx, allocation_id)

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
            return self.commit_allocation(
                tx,
                allocation_id,
                self._saved_unassigned(tx),
                fresh.account_snapshot_id,
                day=today,
            )

    def _plan_unassigned_consumption(
        self, tx: ReadTx, request: Allocation, day: date
    ) -> tuple[Decimal, tuple[ExternalLotDeduction, ...]]:
        external_cash = self.store.get_external_cash(tx)
        if external_cash is None:
            raise Rejected(Problem("read_failed", "归属未确认：缺少已核对的未分配资产账本"))
        remaining_cash = external_cash - request.cash
        if remaining_cash < 0:
            raise Rejected(Problem("insufficient_assets", "未分配现金不足"))
        bucket_cache: dict[tuple[Security, bool], list[tuple[str, int]]] = {}
        deductions: dict[str, int] = {}
        for lot in request.lots:
            key = (lot.security, lot.bought < day)
            if key not in bucket_cache:
                bucket_cache[key] = [
                    (rec.lot_id, rec.shares)
                    for rec in self.store.list_external_lots_for_consumption(tx, lot.security, day, mature=key[1])
                ]
            remaining = lot.shares
            bucket = bucket_cache[key]
            for idx, (lid, available) in enumerate(bucket):
                if available <= 0:
                    continue
                take = min(remaining, available)
                bucket[idx] = (lid, available - take)
                deductions[lid] = deductions.get(lid, 0) + take
                remaining -= take
                if remaining == 0:
                    break
            if remaining:
                raise Rejected(Problem("insufficient_assets", "未分配持仓或可卖量已变化"))
        return remaining_cash, tuple(ExternalLotDeduction(lid, qty) for lid, qty in deductions.items())

    def fee_rule(self, tx: ReadTx) -> FeeRule:
        """
        读取用户明确设置的费用规则；新库尚未设置时不能按零费用规划。
        """
        rule = self.store.get_fee_rule(tx)
        if rule is None:
            raise Rejected(Problem("missing_input", "尚未配置账户费用规则"))
        return rule

    def set_fee_rule(self, rule: FeeRule) -> FeeRule:
        """
        保存后续计划用的账户规则，不改写已有计划或原单。非负约束由 FeeRule 字段在接口边界校验。
        """
        with self.uow.write() as tx:
            self.store.save_fee_rule(tx, rule)
        return rule

    def reserve(self, tx: WriteTx, order_id: str, plan: Plan, account: AccountResources) -> Reservation:
        """
        在发送方事务中按最新账本重验资产约束，再按本地原单身份预占，不自行提交。
        计划的价格、数量、证券和预估费用已在规划时固定，调用方保证同一计划只预占一次。
        """
        pos = plan.position
        cash, shares = self._check_submission(tx, plan, account)
        reservation = Reservation(uuid4().hex, order_id, pos, cash, shares, "active")
        self.store.create_reservation(tx, reservation, plan)
        return reservation

    def check_reserved_submission(
        self,
        tx: ReadTx,
        order_id: str,
        plan: Plan,
        account: AccountResources | None = None,
    ) -> AccountResources:
        """
        复查已预占的固定计划。其他原单的占用仍须扣除，本原单占用须与原计划相符。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param order_id: 本地原单身份。
        :param plan: 固定交易计划。
        :param account: 可选的外部账户推算资源（已排除本原单自身占用）；为空时由过渡账户桥接计算。
        :return: 参与本次复查的账户推算资源。
        """
        resolved = (
            account
            if account is not None
            else self._project_resources(tx, saved_basis=False, exclude_order_id=order_id)
        )
        cash, shares = self._check_submission(tx, plan, resolved, order_id=order_id)
        reserved = self.store.get_active_reservation_for_plan(tx, order_id, plan.plan_id)
        if reserved is None or reserved != (cash, shares):
            raise Rejected(Problem("blocked", "原单的固定资源预占已变化"))
        return resolved

    def _check_submission(
        self,
        tx: ReadTx,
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
        rs = [r for r in self.active_reservations(tx) if r.position.security == pos.security]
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
