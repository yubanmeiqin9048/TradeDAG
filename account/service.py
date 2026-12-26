"""
账户服务：统一管理账户快照、核对结果、滚动推算基准、推算资源查询、采集阻断及跨模块资产归属编排。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from contracts.common import BEIJING, Clock, Problem, Rejected, Security
from contracts.execution import Plan, PlanResources
from contracts.ledger import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountResources,
    AccountSnapshot,
    ProjectedAccountHolding,
)
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.workbench import Allocation, AllocationView, Unassigned
from storage.account import AccountBaselineRecord, AccountStore
from storage.account_state import resource_revision

from .resources import ZERO, AccountLedger, project_resources


class AccountService:
    """
    单账户的保存证据读取、核对基准维护与资源推算服务。

    普通读取均只访问已保存记录，不触发外部采集；跨账本事实在同一调用方短事务内通过 AccountLedger 获取。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        ledger: AccountLedger,
        clock: Clock,
        *,
        store: AccountStore | None = None,
    ) -> None:
        self.uow = uow
        self.ledger = ledger
        self.clock = clock
        self.store = store or AccountStore()

    def latest_account(self) -> AccountSnapshot:
        """
        页面只读最近保存的实测账户快照，未采集时明确返回缺失，不触发外部终端。

        :return: 最近一次保存的 AccountSnapshot。
        :raises Rejected: 尚未保存任何账户快照时抛出 read_failed。
        """
        with self.uow.read() as tx:
            account = self.latest_account_in_tx(tx)
        if account is None:
            raise Rejected(Problem("read_failed", "尚无账户快照，请主动刷新"))
        return account

    def latest_account_in_tx(self, tx: ReadTx) -> AccountSnapshot | None:
        """
        在调用方只读或写事务内读取最近保存的实测账户快照。

        :param tx: 调用方提供的活动事务句柄。
        :return: 最近的 AccountSnapshot，尚未采集时为 None。
        """
        return self.store.latest_account(tx)

    def latest_reconciliation(self) -> AccountReconciliation | None:
        """
        仅返回已保存的最近一次完整核对结果（含失败或部分核验项），不触发外部采集。

        :return: 最近的 AccountReconciliation，未核对过时返回 None。
        """
        with self.uow.read() as tx:
            return self.latest_reconciliation_in_tx(tx)

    def latest_reconciliation_in_tx(self, tx: ReadTx) -> AccountReconciliation | None:
        """
        在调用方事务内读取最近保存的完整核对结果。

        :param tx: 调用方提供的活动事务句柄。
        :return: 最近的 AccountReconciliation 或 None。
        """
        return self.store.latest_reconciliation(tx)

    def baseline_record_in_tx(self, tx: ReadTx) -> AccountBaselineRecord | None:
        """
        在调用方事务内读取当前滚动资源推算基准及其关联的实测快照与基准账本余额。

        :param tx: 调用方提供的活动事务句柄。
        :return: 当前 AccountBaselineRecord，未建立基准时返回 None。
        """
        return self.store.get_baseline(tx)

    def account_resources(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources:
        """
        在同一只读或写事务内按最新核对基准、采集阻断和账本在途预占推算账户资源。

        受阻断或跨日未核对影响的资金与证券数量会置空并保留保存基准及问题列表，用于展示与严格发送准入。

        :param tx: 调用方提供的活动事务句柄。
        :param exclude_order_id: 可选的排除原单身份；发送前复查已预占原单时排除本原单自身占用。
        :return: 账户推算资源视图。
        """
        return self._project_resources(tx, saved_basis=False, exclude_order_id=exclude_order_id)

    def saved_resources(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> AccountResources:
        """
        在同一事务内基于已保存的核对基准计算资源数值并同时附带当前问题列表，不因阻断而隐藏基准推算数值。

        :param tx: 调用方提供的活动事务句柄。
        :param exclude_order_id: 可选的排除原单身份。
        :return: 保留基准推算数值及全部当前问题的 AccountResources。
        """
        return self._project_resources(tx, saved_basis=True, exclude_order_id=exclude_order_id)

    def _project_resources(
        self, tx: ReadTx, *, saved_basis: bool, exclude_order_id: str | None = None
    ) -> AccountResources:
        record = self.store.get_baseline(tx)
        issues = self.store.list_blockers(tx)
        cash_sync = self.ledger.latest_cash_sync(tx)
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
        cash, holdings = self.ledger.account_book(tx, baseline.covered_through)
        active = self.ledger.active_reservations(tx, exclude_order_id=exclude_order_id)
        available, projected = project_resources(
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
                prior = projected.get(security)
                projected[security] = ProjectedAccountHolding(prior.security if prior else security, None, None)
        return AccountResources(
            baseline,
            None if scopes & {"all", "cash"} else available,
            tuple(sorted(projected.values(), key=lambda h: (h.security.market, h.security.code))),
            issues,
            cash_sync,
        )

    def plan_resources(self, tx: ReadTx, plan: Plan) -> PlanResources:
        """
        在同一只读事务内组合交易单元账本与账户推算资源，返回固定计划金额、可用资源及影响该计划的问题范围。

        :param tx: 调用方提供的活动只读事务句柄。
        :param plan: 待查询资源的固定交易计划。
        :return: 计划资源展示视图。
        """
        pos = plan.position
        unit = self.ledger.get_unit(tx, pos.unit_id)
        holding = next((p for p in self.ledger.positions(tx, (pos.unit_id,)) if p.position == pos), None)
        if unit.environment == "simulated":
            return PlanResources(
                plan.limit_price * plan.shares,
                max(ZERO, unit.cash - unit.reserved_cash),
                holding.sellable_shares if holding else 0,
                max(0, unit.config.max_holdings - unit.occupied_holding_quota),
                None,
                (),
                None,
                None,
                environment="simulated",
            )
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
            environment="live",
        )

    def latest_unassigned(self) -> Unassigned:
        """
        在同一只读快照内读取已保存基准下的未分配资产与差异提示，不触发外部采集。

        :return: 当前未分配现金、持仓与差异提示视图。
        :raises Rejected: 尚未保存任何账户快照时抛出 read_failed。
        """
        with self.uow.read() as tx:
            return self.unassigned_in_tx(tx)

    def unassigned_in_tx(self, tx: ReadTx) -> Unassigned:
        """
        在调用方事务内组合保存基准推算资源与交易单元账本，计算当前未分配资产视图。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :return: Unassigned 视图。
        :raises Rejected: 既无核对基准又无账户快照时抛出 read_failed。
        """
        account = self.saved_resources(tx)
        if account.baseline is None:
            snapshot = self.latest_account_in_tx(tx)
            if snapshot is None:
                raise Rejected(Problem("read_failed", "尚无账户快照，请主动刷新"))
            return self.ledger.unassigned_from_snapshot(tx, snapshot)
        units = {unit.unit_id: unit for unit in self.ledger.units(tx, ()) if unit.environment == "live"}
        unit_cash = sum((unit.cash - unit.reserved_cash for unit in units.values()), ZERO)
        cash = None if account.available_cash is None else max(ZERO, account.available_cash - unit_cash)
        owned: Counter[Security] = Counter()
        sellable: Counter[Security] = Counter()
        for position in (
            self.ledger.positions(tx, tuple(units), as_of=account.baseline.covered_through) if units else ()
        ):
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
        differences = {blocker.message for unit in units.values() for blocker in unit.blockers}
        differences.update(issue.reason for issue in account.issues)
        return Unassigned(
            account_snapshot_id=account.baseline.account_snapshot_id,
            snapshot_received_at=account.baseline.snapshot_received_at,
            cash=cash,
            holdings=tuple(holdings),
            differences=tuple(sorted(differences)),
        )

    def preview_allocation(self, request: Allocation) -> AllocationView:
        """
        按本地保存的账户未分配资产与交易单元占用固定归属预览，不采集外部终端或预占资产。

        :param request: 归属预览请求。
        :return: 已落盘的 preview 状态 AllocationView。
        """
        with self.uow.write() as tx:
            assets = self.unassigned_in_tx(tx)
            return self.ledger.preview_allocation_in_tx(
                tx,
                assets,
                request,
                day=self.clock.now().astimezone(BEIJING).date(),
            )

    def get_allocation(self, allocation_id: str) -> AllocationView:
        """
        在独立只读短事务内按身份读取已保存的资产归属记录，不触发外部核对。

        :param allocation_id: 归属预览或已确认归属的身份。
        :return: 对应的 AllocationView。
        """
        with self.uow.read() as tx:
            return self.get_allocation_in_tx(tx, allocation_id)

    def get_allocation_in_tx(self, tx: ReadTx, allocation_id: str) -> AllocationView:
        """
        在调用方事务内按身份读取资产归属记录。

        :param tx: 调用方提供的活动事务句柄。
        :param allocation_id: 归属记录身份。
        :return: 对应的 AllocationView。
        """
        return self.ledger.get_allocation(tx, allocation_id)

    def commit_confirmed_allocation(self, tx: WriteTx, allocation_id: str, snapshot_id: str) -> AllocationView:
        """
        在外层完成账户核对及基准检查后的写事务内，按当前未分配资产提交归属确认，并同步当前基准的账本持仓可卖口径；已确认时幂等返回。

        :param tx: 调用方提供的活动写事务句柄。
        :param allocation_id: 待确认的归属预览身份。
        :param snapshot_id: 本轮核对确立的账户快照身份。
        :return: 已确认的 AllocationView。
        """
        view = self.ledger.get_allocation(tx, allocation_id)
        if view.status == "confirmed":
            return view
        today = self.clock.now().astimezone(BEIJING).date()
        record = self.store.get_baseline(tx)
        before_holdings = self.ledger.account_book(tx, record.baseline.covered_through)[1] if record is not None else {}
        confirmed = self.ledger.commit_allocation(
            tx,
            allocation_id,
            self.unassigned_in_tx(tx),
            snapshot_id,
            day=today,
        )
        if record is not None:
            _, after_holdings = self.ledger.account_book(tx, record.baseline.covered_through)
            sellable_deltas = {
                security: (
                    after.sellable_shares
                    - before_holdings.get(security, AccountHolding(security, 0, 0)).sellable_shares
                )
                for security, after in after_holdings.items()
            }
            if any(sellable_deltas.values()):
                refreshed_holdings = tuple(
                    AccountHolding(
                        holding.security,
                        holding.shares,
                        min(
                            holding.shares,
                            max(0, holding.sellable_shares + sellable_deltas.get(holding.security, 0)),
                        ),
                    )
                    for holding in record.holdings_at_read
                )
                self.store.save_baseline(
                    tx,
                    record.baseline,
                    record.cash_at_read,
                    refreshed_holdings,
                    record.reservations_at_read,
                )
        return confirmed

    def save_reconciled_account(self, tx: WriteTx, snapshot: AccountSnapshot) -> None:
        """
        在核对写事务内校验资源版本、快照单调时间与身份一致性，保存实测快照并刷新各单元账本差异。

        :param tx: 调用方提供的活动写事务句柄。
        :param snapshot: 已通过终端边界校验的实测账户快照。
        :raises Rejected: 资源版本变化、快照时间倒退或同身份内容矛盾时抛出。
        """
        if snapshot.resource_revision != resource_revision(tx):
            raise Rejected(Problem("busy", "账户证据之后有资源变化，请重新读取"))
        latest = self.store.latest_account(tx)
        if latest is not None and latest.received_at > snapshot.received_at:
            raise Rejected(Problem("busy", "账户证据早于已核对的快照，请重新读取"))
        existing = self.store.get_account(tx, snapshot.account_snapshot_id)
        if existing is not None and existing != snapshot:
            raise Rejected(Problem("insufficient_evidence", "同一账户快照身份出现不同事实"))
        if existing is None:
            self.store.insert_account(tx, snapshot)
        self.ledger.replace_unit_differences(tx, snapshot)

    def save_account_baseline(self, tx: WriteTx, baseline: AccountBaseline) -> None:
        """
        在核对写事务内固定本轮已纳入的账本余额、持仓与活动预占并写入滚动推算基准。

        :param tx: 调用方提供的活动写事务句柄。
        :param baseline: 本轮成功核对确立的账户推算基准元数据。
        """
        cash, holdings = self.ledger.account_book(tx, baseline.covered_through)
        active = self.ledger.active_reservations(tx)
        self.store.save_baseline(tx, baseline, cash, tuple(holdings.values()), active)

    def basis_matches(self, tx: ReadTx, snapshot_id: str) -> bool:
        """
        在调用方事务内核验指定实测快照是否仍为当前滚动推算基准的依据快照。

        :param tx: 调用方提供的活动事务句柄。
        :param snapshot_id: 待比对的实测快照身份。
        :return: 匹配返回 True，否则返回 False。
        """
        return self.store.baseline_snapshot_id(tx) == snapshot_id

    def unconfirmed_holdings(self, tx: ReadTx, account: AccountSnapshot) -> set[Security]:
        """
        全量归属无法提交时，找出新实测持仓总量与账本不符，或扣减在途预占后可卖量低于当前保存基准的证券集合。

        :param tx: 调用方提供的活动事务句柄。
        :param account: 本轮读取到的实测账户快照。
        :return: 需阻断的证券集合。
        """
        _, mismatched = self.ledger.account_totals_match(tx, account)
        day = account.received_at.astimezone(BEIJING).date()
        cash, holdings = self.ledger.account_book(tx, day)
        reservations = self.ledger.active_reservations(tx)
        _, measured = project_resources(
            account,
            cash,
            tuple(holdings.values()),
            reservations,
            cash,
            holdings,
            reservations,
        )
        previous = self.saved_resources(tx)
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

    def save_reconciliation(self, tx: WriteTx, result: AccountReconciliation) -> None:
        """
        在核对写事务内保存最近一次完整核对结果。
        """
        self.store.save_reconciliation(tx, result)

    def list_blockers(self, tx: ReadTx) -> tuple[AccountResourceIssue, ...]:
        """
        在调用方事务内读取全部当前采集阻断。
        """
        return self.store.list_blockers(tx)

    def upsert_blocker(self, tx: WriteTx, issue: AccountResourceIssue) -> None:
        """
        在调用方写事务内写入或更新单条采集阻断。
        """
        self.store.upsert_blocker(tx, issue)

    def replace_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        """
        在调用方写事务内整表替换当前采集阻断集合。
        """
        self.store.replace_blockers(tx, issues)
