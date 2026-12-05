"""
单账户下各交易单元的资产与原单占用。管理命令开启短事务，执行侧参与者只使用传入的连接。
"""

import json
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from sqlite3 import Connection
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import MarketData
from contracts.execution import Plan, PlanResources, TradingTerminal
from contracts.ledger import (
    AccountHolding,
    AccountReconciliation,
    AccountSnapshot,
    DifferenceCode,
    FeeRule,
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


def _json(value: object) -> str:
    return json.dumps(TypeAdapter(type(value)).dump_python(value, mode="json"), sort_keys=True, ensure_ascii=False)


def _check_config(config: UnitConfig) -> None:
    if not config.name.strip() or config.max_holdings < 1:
        raise Rejected(Problem("invalid", "单元名称或持股名额无效"))


class WorkbenchLedger(ExternalSettlement):
    """
    账户证据与日历由组装方注入；构造时不访问终端或数据库。
    管理命令直接写入，不保存请求收据：创建类重试至多多出可见的重复资源，
    归属确认按预览身份天然幂等。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        market: MarketData,
        terminal: TradingTerminal,
        clock: Clock,
        *,
        unit_references: Callable[[Connection, str], tuple[str, ...]] | None = None,
    ) -> None:
        self.uow = uow
        self.market = market
        self.terminal = terminal
        self.clock = clock
        self.unit_references = unit_references
        self.reconcile_account: Callable[[], AccountReconciliation] | None = None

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

    def _capture(self) -> AccountSnapshot:
        # 终端适配层已将插件异常和超时统一转为 Rejected。
        return self.terminal.account(self.clock.now() + timedelta(seconds=5))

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
        positions = self.positions(tx, ())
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

    def _observe(self, tx: Connection, snapshot: AccountSnapshot) -> Unassigned:
        if snapshot.resource_revision != resource_revision(tx):
            raise Rejected(Problem("busy", "账户证据之后有资源变化，请重新读取"))
        assets, differences = self._assets(tx, snapshot)
        latest = tx.execute("SELECT snapshot FROM wb_account ORDER BY rowid DESC LIMIT 1").fetchone()
        if latest and TypeAdapter(AccountSnapshot).validate_json(latest[0]).received_at > snapshot.received_at:
            raise Rejected(Problem("busy", "账户证据早于已核对的快照，请重新读取"))
        row = tx.execute("SELECT snapshot FROM wb_account WHERE id=?", (snapshot.account_snapshot_id,)).fetchone()
        if row and TypeAdapter(AccountSnapshot).validate_json(row[0]) != snapshot:
            raise Rejected(Problem("insufficient_evidence", "同一账户快照身份出现不同事实"))
        if not row:
            tx.execute("INSERT INTO wb_account VALUES(?,?)", (snapshot.account_snapshot_id, _json(snapshot)))
        self._store_differences(tx, differences)
        return assets

    def account_snapshot(self) -> AccountSnapshot:
        """
        在事务外取得账户证据后保存，以供归属表单按身份追查。
        """
        snapshot = self._capture()
        with self.uow.write() as tx:
            self._observe(tx, snapshot)
        return snapshot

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
        返回固定计划金额及当前单元、账户可用资源；同日五秒或资源版本校验失效时标记过期并留空。
        """
        pos = plan.position
        unit = self.get_unit(tx, pos.unit_id)
        holding = next((p for p in self.positions(tx, (pos.unit_id,)) if p.position == pos), None)
        account = self._latest_account(tx)
        cash = sellable = None
        expired = account is not None and (
            not account.is_fresh(self.clock.now()) or account.resource_revision != resource_revision(tx)
        )
        if account and not expired:
            available, shares = self._resources(tx, account)
            cash = available if account.available_cash is not None else None
            sellable = shares.get(pos.security, 0)
        return PlanResources(
            plan.limit_price * plan.shares,
            max(ZERO, unit.cash - unit.reserved_cash),
            holding.sellable_shares if holding else 0,
            max(0, unit.config.max_holdings - unit.occupied_holding_quota),
            expired,
            account.received_at if account else None,
            cash,
            sellable,
        )

    def latest_reconciliation(self) -> AccountReconciliation | None:
        """
        仅返回已保存的最近一次完整核对结果（含失败项）。
        """
        with self.uow.read() as tx:
            row = tx.execute("SELECT result FROM wb_reconciliation WHERE id=1").fetchone()
        return TypeAdapter(AccountReconciliation).validate_json(row[0]) if row else None

    def save_reconciled_account(self, tx: Connection, snapshot: AccountSnapshot) -> None:
        """
        在核对事务内保存实测快照和最新账本差异。
        """
        self._observe(tx, snapshot)

    def latest_unassigned(self) -> Unassigned:
        """
        使用已保存账户事实展示未分配资产，陈旧时间由账户快照一并展示。
        """
        snapshot = self.latest_account()
        with self.uow.read() as tx:
            return self._assets(tx, snapshot)[0]

    def reconcile_differences(self, tx: Connection, account: AccountSnapshot) -> None:
        """
        成交归属完成后按同事务最新账本重算差异，解除已经配平的旧单元阻断。
        """
        _, differences = self._assets(tx, account)
        self._store_differences(tx, differences)

    def unassigned_assets(self) -> Unassigned:
        """
        对新取得的账户快照与所有单元作差，不按外部余额改写单元现金。
        """
        snapshot = self._capture()
        with self.uow.write() as tx:
            return self._observe(tx, snapshot)

    def _check_allocation(self, tx: Connection, account: AccountSnapshot, request: Allocation) -> None:
        unit = self.get_unit(tx, request.unit_id)
        assets, differences = self._assets(tx, account)
        if unit.archived or differences.get(unit.unit_id):
            raise Rejected(Problem("blocked", "单元已归档或有待核对资产差异"))
        if not request.cash and not request.lots:
            raise Rejected(Problem("invalid", "归属必须指定现金或批次"))
        if assets.cash is None:
            raise Rejected(Problem("read_failed", "归属等待有效现金证据"))
        if request.cash > assets.cash:
            raise Rejected(Problem("insufficient_assets", "未分配现金不足"))
        holdings = {h.security: h for h in assets.holdings}
        occupied = {lot.position.security for lot in self.lots(tx, (unit.unit_id,))}
        active = [r for r in self.reservations(tx, ()) if r.status == "active"]
        inflight = {r.position.security for r in active if r.position.unit_id == unit.unit_id}
        # 终端余额和持仓可能先于本地成交回报。未核清卖单收入或同股买入份额，不能作为他人的期初资产。
        requested = {lot.security for lot in request.lots}
        if any((request.cash and r.shares) or (r.cash and r.position.security in requested) for r in active):
            raise Rejected(Problem("blocked", "该资产可能含未入账成交，请先核对在途原单"))
        shares = Counter()
        mature = Counter()
        today = self.clock.now().astimezone(BEIJING).date()
        for lot in request.lots:
            if (
                market_for(lot.security.code) != lot.security.market
                or lot.amount <= 0
                or lot.fee < 0
                or lot.bought > today
                or self.market.trading_day(lot.bought) != "open"
            ):
                raise Rejected(Problem("invalid", "批次证券、金额、费用或买入日无效"))
            shares[lot.security] += lot.shares
            if lot.bought < today:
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
        固定表单与预览身份，不预占或改变余额；按新采集的账户事实核对。
        request.account_snapshot_id 只记录用户填表时看到的快照，供展示追查。
        """
        fresh = self._capture()
        with self.uow.write() as tx:
            self._observe(tx, fresh)
            self._check_allocation(tx, fresh, request)
            result = AllocationView(allocation_id=uuid4().hex, allocation=request, status="preview")
            tx.execute(
                "INSERT INTO wb_allocation VALUES(?,?,?,NULL)",
                (result.allocation_id, request.model_dump_json(), result.status),
            )
            return result

    def _allocation(self, tx: Connection, aid: str) -> AllocationView:
        row = tx.execute("SELECT body,status FROM wb_allocation WHERE id=?", (aid,)).fetchone()
        if not row:
            raise Rejected(Problem("not_found", "找不到归属预览"))
        return AllocationView(allocation_id=aid, allocation=Allocation.model_validate_json(row[0]), status=row[1])

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
        """
        确认前重新取得账户事实，写锁内重验所有归属与占用；同一预览重复确认只分配一次。
        """
        with self.uow.read() as tx:
            view = self._allocation(tx, allocation_id)
        if view.status == "confirmed":
            return view
        fresh = self._capture()
        with self.uow.write() as tx:
            view = self._allocation(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self._observe(tx, fresh)
            request = view.allocation
            self._check_allocation(tx, fresh, request)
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
            baseline = tx.execute("SELECT cash FROM wb_external_cash WHERE id=1").fetchone()
            if baseline:
                remaining_cash = Decimal(baseline[0]) - request.cash
                if remaining_cash < 0:
                    raise Rejected(Problem("blocked", "归属超出已核对未分配现金，请重新同步账户"))
                tx.execute("UPDATE wb_external_cash SET cash=? WHERE id=1", (str(remaining_cash),))
                for lot in request.lots:
                    remaining = lot.shares
                    rows = tx.execute(
                        "SELECT id,shares FROM wb_external_lot WHERE market=? AND code=? AND (bought<?)=? AND shares>0 ORDER BY bought,rowid",
                        (
                            lot.security.market,
                            lot.security.code,
                            self.clock.now().astimezone(BEIJING).date().isoformat(),
                            int(lot.bought < self.clock.now().astimezone(BEIJING).date()),
                        ),
                    ).fetchall()
                    for lid, quantity in rows:
                        take = min(remaining, quantity)
                        tx.execute("UPDATE wb_external_lot SET shares=shares-? WHERE id=?", (take, lid))
                        remaining -= take
                    if remaining:
                        raise Rejected(Problem("blocked", "归属超出已核对未分配批次"))
            tx.execute(
                "UPDATE wb_allocation SET status='confirmed',confirmed_snapshot=? WHERE id=?",
                (fresh.account_snapshot_id, allocation_id),
            )
            return self._allocation(tx, allocation_id)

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

    def reserve(self, tx: Connection, order_id: str, plan: Plan, account: AccountSnapshot) -> Reservation:
        """
        在发送方事务中按最新账本重验资产约束，再按本地原单身份预占，不自行提交。
        计划的价格、数量、证券和预估费用已在规划时固定，调用方保证同一计划只预占一次。
        """
        pos, side = plan.position, plan.side
        key = pos.unit_id
        amount = plan.limit_price * plan.shares
        self._observe(tx, account)
        unit = self.get_unit(tx, key)
        blockers = submission_blockers(unit.blockers, side)
        if unit.archived or blockers:
            raise Rejected(Problem("blocked", "单元已归档或存在待核对差异"))
        rs = [r for r in self.reservations(tx, ()) if r.status == "active" and r.position.security == pos.security]
        if any((r.shares > 0) == (side == "buy") for r in rs):
            raise Rejected(Problem("blocked", "同一账户同股存在反向原单占用"))
        holding = next((p for p in self.positions(tx, (key,)) if p.position == pos), None)
        cash, shares = ZERO, 0
        if side == "buy":
            if holding or any(r.position == pos for r in rs) or unit.occupied_holding_quota >= unit.config.max_holdings:
                raise Rejected(Problem("blocked", "不得加仓或超过单元持股名额"))
            cash = amount + plan.estimated_fee
            if min(unit.cash - unit.reserved_cash, self.available_cash(tx, account)) < cash:
                raise Rejected(Problem("insufficient_assets", "单元或账户可用现金不足"))
        else:
            shares = plan.shares
            if not holding or min(holding.sellable_shares, self.available_shares(tx, account, pos.security)) < shares:
                raise Rejected(Problem("insufficient_assets", "原单元或账户可卖量不足"))
        rid = uuid4().hex
        tx.execute(
            "INSERT INTO wb_reservation VALUES(?,?,?,?,?,?,?,?,?,'active')",
            (rid, order_id, plan.plan_id, _json(plan), key, pos.security.market, pos.security.code, str(cash), shares),
        )
        return Reservation(rid, order_id, pos, cash, shares, "active")
