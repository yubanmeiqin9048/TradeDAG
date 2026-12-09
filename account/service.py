"""
账户服务：统一管理账户快照、核对结果、滚动推算基准、推算资源查询、采集阻断及跨模块资产归属编排。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, datetime

from app.plugin_api.terminal import FillEvidence
from contracts.common import Clock, Problem, Rejected, Security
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
from management.forms import Allocation, AllocationView, Unassigned
from storage.account import AccountStore, CollectionCoverage
from storage.account_state import resource_revision

from .resources import BEIJING, ZERO, AccountLedger, project_resources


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
        self.reconcile_account: Callable[[], AccountReconciliation] | None = None
        self.require_account_allocation: Callable[[ReadTx, AccountReconciliation], None] | None = None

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

    def refresh_account(self) -> AccountReconciliation:
        """
        触发一次主动完整账户核对；仅显式刷新入口调用，普通查询不调用本方法。

        :return: 本轮完整核对结果。
        :raises Rejected: 工作台未装配完整账户核对时抛出 unsupported。
        """
        if self.reconcile_account is None:
            raise Rejected(Problem("unsupported", "工作台未装配完整账户核对"))
        return self.reconcile_account()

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
                projected[security] = ProjectedAccountHolding(security, None, None)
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
        units = self.ledger.units(tx, ())
        unit_cash = sum((unit.cash - unit.reserved_cash for unit in units), ZERO)
        cash = None if account.available_cash is None else max(ZERO, account.available_cash - unit_cash)
        owned: Counter[Security] = Counter()
        sellable: Counter[Security] = Counter()
        for position in self.ledger.positions(tx, (), as_of=account.baseline.covered_through):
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

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
        """
        确认资产归属前执行完整账户核对，并在短写事务内重验当前基准、阻断与未分配资产；重复确认幂等返回。

        :param allocation_id: 待确认的归属预览身份。
        :return: 已确认的 AllocationView。
        """
        with self.uow.read() as tx:
            view = self.ledger.get_allocation(tx, allocation_id)
        if view.status == "confirmed":
            return view
        if self.reconcile_account is None or self.require_account_allocation is None:
            raise Rejected(Problem("unsupported", "工作台未装配完整账户核对"))
        result = self.reconcile_account()
        with self.uow.write() as tx:
            view = self.ledger.get_allocation(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self.require_account_allocation(tx, result)
            fresh = result.snapshot
            assert fresh is not None
            today = self.clock.now().astimezone(BEIJING).date()
            return self.ledger.commit_allocation(
                tx,
                allocation_id,
                self.unassigned_in_tx(tx),
                fresh.account_snapshot_id,
                day=today,
            )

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

    # 以下窄接口供采集入口在同事务内读写账户核对拥有的持久化状态，避免双写或直接操作存储表。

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

    def list_blocker_reasons(self, tx: ReadTx) -> tuple[str, ...]:
        """
        在调用方事务内读取去重且有序的当前采集阻断原因列表。
        """
        return self.store.list_blocker_reasons(tx)

    def upsert_blocker(self, tx: WriteTx, issue: AccountResourceIssue) -> None:
        """
        在调用方写事务内写入或更新单条采集阻断。
        """
        self.store.upsert_blocker(tx, issue)

    def insert_blocker_if_absent(self, tx: WriteTx, issue: AccountResourceIssue) -> bool:
        """
        在调用方写事务内仅于同范围无既有阻断时写入新阻断。
        """
        return self.store.insert_blocker_if_absent(tx, issue)

    def upsert_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        """
        在调用方写事务内批量写入或更新多条采集阻断。
        """
        self.store.upsert_blockers(tx, issues)

    def replace_blockers(self, tx: WriteTx, issues: Sequence[AccountResourceIssue]) -> None:
        """
        在调用方写事务内整表替换当前采集阻断集合。
        """
        self.store.replace_blockers(tx, issues)

    def clear_cash_blockers(self, tx: WriteTx) -> None:
        """
        在调用方写事务内清除现金范围采集阻断。
        """
        self.store.delete_blockers_by_scope(tx, "cash")

    def clear_tracking_read_failure_blockers(self, tx: WriteTx, prefix: str) -> None:
        """
        在调用方写事务内清除指定原因前缀的临时原单跟踪读取失败阻断。
        """
        self.store.delete_all_blockers_with_reason_prefix(tx, prefix)

    def get_coverage(self, tx: ReadTx) -> CollectionCoverage:
        """
        在调用方事务内读取账户活动连续覆盖状态。
        """
        return self.store.get_coverage(tx)

    def mark_restart_pending(self, tx: WriteTx, reason: str) -> None:
        """
        在启动恢复写事务内重置上次采集时间并标记待补采原因。
        """
        self.store.mark_restart_pending(tx, reason)

    def save_coverage(
        self,
        tx: WriteTx,
        *,
        baseline_at: datetime,
        covered_through: date,
        checked_at: datetime,
    ) -> None:
        """
        在核对写事务内推进连续活动覆盖起点、覆盖日水位与核对时间。
        """
        self.store.save_coverage(tx, baseline_at=baseline_at, covered_through=covered_through, checked_at=checked_at)

    def record_collection_reason(self, tx: WriteTx, reason: str) -> None:
        """
        在核对写事务内记录最近采集失败原因，不回退已有覆盖水位。
        """
        self.store.record_collection_reason(tx, reason)

    def update_checked_at(self, tx: WriteTx, checked_at: datetime) -> None:
        """
        在调用方写事务内更新最近活动观测或核对时间。
        """
        self.store.update_checked_at(tx, checked_at)

    def update_reason(self, tx: WriteTx, reason: str) -> None:
        """
        在调用方写事务内更新覆盖记录的当前限制原因。
        """
        self.store.update_reason(tx, reason)

    def has_seen_activity(self, tx: ReadTx, identity: str) -> bool:
        """
        在调用方事务内判断指定外部成交活动是否已被观测记录。
        """
        return self.store.has_seen_activity(tx, identity)

    def get_seen_activity(self, tx: ReadTx, identity: str) -> FillEvidence | None:
        """
        在调用方事务内读取已记录的外部成交活动证据。
        """
        return self.store.get_seen_activity(tx, identity)

    def record_seen_activities(self, tx: WriteTx, items: Sequence[tuple[str, FillEvidence]]) -> None:
        """
        在调用方写事务内幂等批量记录已观测外部成交活动证据。
        """
        self.store.record_seen_activities(tx, items)
