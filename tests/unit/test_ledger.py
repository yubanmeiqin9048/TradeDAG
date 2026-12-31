from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import cast
from weakref import WeakKeyDictionary

import pytest

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import ReadTx, UnitOfWork
from tradedag.kernel.types import PositionKey, Problem, Rejected, Security, Side
from tradedag.market.models import MarketData
from tradedag.platform.db.cluster import WorkbenchDatabase
from tradedag.platform.db.schema import resource_revision
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading.account import AccountService
from tradedag.trading.coordinator import TradingCoordinator
from tradedag.trading.ledger import WorkbenchLedger
from tradedag.trading.ledger._sql import PortfolioStore
from tradedag.trading.models import (
    AccountBaseline,
    AccountFreeze,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountSnapshot,
    AllocateLot,
    Allocation,
    FeeRule,
    Fill,
    Order,
    Plan,
    ReconciliationCheck,
    ReconciliationChecks,
    Reservation,
    TerminalOrderEvidence,
    UnitConfig,
)
from tradedag.workflow.models import Pricing, TradeRule

NOW = datetime(2026, 11, 23, 10, tzinfo=timezone(timedelta(hours=8)))
STOCK = Security("SH", "600000")
CONFIG = UnitConfig("长线", 2)


class Evidence:
    def __init__(self, db: UnitOfWork) -> None:
        self.db = db
        self.snapshot = AccountSnapshot("s1", NOW, D(10000), (AccountHolding(STOCK, 300, 300),), D(0), 0)

    @property
    def snapshot(self) -> AccountSnapshot:
        with self.db.read() as tx:
            revision = resource_revision(tx)
        identity = self._snapshot.account_snapshot_id.split(":revision=")[0]
        return replace(
            self._snapshot,
            resource_revision=revision,
            account_snapshot_id=f"{identity}:revision={revision}" if revision else identity,
        )

    @snapshot.setter
    def snapshot(self, value: AccountSnapshot) -> None:
        self._snapshot = value

    def account(self, deadline: datetime) -> AccountSnapshot:
        assert deadline > NOW
        return self.snapshot

    def query(self, order: Order, deadline: datetime) -> TerminalOrderEvidence:
        assert deadline > NOW
        fill = Fill("identified", order.order_id, "ext", NOW.date(), 100, D(1000))
        return TerminalOrderEvidence(
            "ev", order.order_id, "ext", NOW, NOW.date(), "离线原单回报", "remainder_cancelled", 100, 200, (fill,)
        )

    def now(self) -> datetime:
        return NOW

    def monotonic(self) -> float:
        return 0

    def trading_day(self, day: date) -> str:
        return "open" if day.weekday() < 5 else "closed"

    def held_days(self, bought: date, as_of: date) -> int:
        return sum((bought + timedelta(days=i)).weekday() < 5 for i in range(1, (as_of - bought).days + 1))


type LedgerDesk = tuple[WorkbenchLedger, AccountService, MemoryUnitOfWork, Evidence]


@pytest.fixture
def desk():
    db = MemoryUnitOfWork()
    facts = Evidence(db)
    ledger = WorkbenchLedger(db, cast(MarketData, facts), facts)
    account = AccountService(db, ledger, facts)
    wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))
    try:
        yield ledger, account, db, facts
    finally:
        db.close()


@pytest.fixture
def disk_desk(tmp_path: Path):
    db = replace(WorkbenchDatabase.initialize(tmp_path / "ledger", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    facts = Evidence(db)
    ledger = WorkbenchLedger(db, cast(MarketData, facts), facts)
    account = AccountService(db, ledger, facts)
    wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))
    return ledger, account, db, facts


class FixtureAccountOrchestrator:
    def __init__(
        self,
        account: AccountService,
        ledger: WorkbenchLedger,
        read_account: Callable[[datetime], AccountSnapshot],
    ) -> None:
        self.account = account
        self.ledger = ledger
        self.read_account = read_account

    def refresh_account(self) -> AccountReconciliation:
        now = self.ledger.clock.now()
        snapshot = self.read_account(now + timedelta(seconds=5))
        day = now.date()
        verified = ReconciliationCheck("verified", None)
        cash = verified if snapshot.available_cash is not None else ReconciliationCheck("failed", "现金证据不可用")
        checks = ReconciliationChecks(verified, verified, cash, verified, verified)
        result = AccountReconciliation(cash == verified, now, day, checks, snapshot)
        if not result.complete:
            return result
        with self.ledger.uow.write() as tx:
            self.account.save_reconciled_account(tx, snapshot)
            self.ledger.establish_external_baseline(tx, snapshot)
            self.account.save_account_baseline(
                tx,
                AccountBaseline(
                    snapshot.account_snapshot_id, snapshot.received_at, now, now, day, day, snapshot.resource_revision
                ),
            )
            self.account.save_reconciliation(tx, result)
        return result

    def require_allocation(self, tx: ReadTx, result: AccountReconciliation) -> None:
        if not result.complete:
            raise Rejected(Problem("read_failed", result.checks.cash.reason or "账户证据不可用"))
        assert result.snapshot is not None
        assert self.account.basis_matches(tx, result.snapshot.account_snapshot_id)

    def confirm_allocation(self, allocation_id: str):
        view = self.account.get_allocation(allocation_id)
        if view.status == "confirmed":
            return view
        result = self.refresh_account()
        with self.ledger.uow.write() as tx:
            view = self.account.get_allocation_in_tx(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self.require_allocation(tx, result)
            assert result.snapshot is not None
            return self.account.commit_confirmed_allocation(tx, allocation_id, result.snapshot.account_snapshot_id)


_FIXTURE_ORCHESTRATORS: WeakKeyDictionary[AccountService, FixtureAccountOrchestrator | TradingCoordinator] = (
    WeakKeyDictionary()
)


def wire_fixture_reconciliation(
    account: AccountService,
    ledger: WorkbenchLedger,
    read_account: Callable[[datetime], AccountSnapshot],
) -> FixtureAccountOrchestrator:
    orchestrator = FixtureAccountOrchestrator(account, ledger, read_account)
    _FIXTURE_ORCHESTRATORS[account] = orchestrator
    return orchestrator


def register_fixture_orchestrator(account: AccountService, orchestrator: TradingCoordinator) -> None:
    _FIXTURE_ORCHESTRATORS[account] = orchestrator


def fixture_orchestrator(account: AccountService) -> FixtureAccountOrchestrator | TradingCoordinator:
    return _FIXTURE_ORCHESTRATORS[account]


def reconcile_fixture(account: AccountService) -> AccountSnapshot:
    result = fixture_orchestrator(account).refresh_account()
    assert result.snapshot is not None
    return result.snapshot


def confirm_allocation_fixture(account: AccountService, allocation_id: str):
    return fixture_orchestrator(account).confirm_allocation(allocation_id)


def test_unit_commands_persist_across_reopen(disk_desk):
    ledger, _account, db, facts = disk_desk
    first = ledger.create_unit(CONFIG)
    changed = ledger.edit_unit(first.unit_id, replace(CONFIG, max_holdings=3))
    reopened = WorkbenchLedger(
        replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF"), facts, facts
    )
    with db.read() as tx:
        assert reopened.units(tx, ()) == (changed,)
    assert reopened.archive_unit(first.unit_id).archived


def allocate(account: AccountService, uid: str, cash=0, lots=()):
    snapshot = reconcile_fixture(account)
    preview = account.preview_allocation(
        Allocation(unit_id=uid, account_snapshot_id=snapshot.account_snapshot_id, cash=D(cash), lots=lots)
    )
    return confirm_allocation_fixture(account, preview.allocation_id)


def lot(shares, bought, amount, fee):
    return AllocateLot(security=STOCK, shares=shares, bought=bought, amount=D(amount), fee=D(fee))


def test_ownership_confirmation_rechecks_and_cannot_distribute_twice(desk):
    ledger, account, db, facts = desk
    first = ledger.create_unit(CONFIG).unit_id
    second = ledger.create_unit(CONFIG).unit_id
    request = Allocation(
        unit_id=first,
        account_snapshot_id=reconcile_fixture(account).account_snapshot_id,
        cash=D(6000),
        lots=(lot(200, date(2026, 11, 20), 2000, 5),),
    )
    pending = account.preview_allocation(request)
    competing = account.preview_allocation(request.model_copy(update={"unit_id": second}))
    facts.snapshot = replace(facts.snapshot, account_snapshot_id="s2", available_cash=None, frozen_cash=None)
    with pytest.raises(Rejected, match="现金证据"):
        confirm_allocation_fixture(account, pending.allocation_id)
    facts.snapshot = replace(facts.snapshot, account_snapshot_id="s3", available_cash=D(8000), frozen_cash=D(0))
    confirmed = confirm_allocation_fixture(account, pending.allocation_id)
    assert confirm_allocation_fixture(account, confirmed.allocation_id) == confirmed
    with pytest.raises(Rejected):
        confirm_allocation_fixture(account, competing.allocation_id)
    unassigned = account.latest_unassigned()
    assert (unassigned.cash, unassigned.holdings) == (D(2000), (AccountHolding(STOCK, 100, 100),))
    with db.read() as tx:
        assert ledger.positions(tx, (second,)) == ()
        assert ledger.units(tx, (first,))[0].cash == 6000
        assert ledger.positions(tx, (first,))[0].cost_price == D("10.025")
    with pytest.raises(Rejected):
        ledger.archive_unit(first)


RULE = FeeRule(D("0.002"), D(5), D(0), D("0.001"), D("0.00025"), D(5))


def plan(uid: str, side: Side = "buy", *, shares: int = 300, fee: str = "6", stock: Security = STOCK) -> Plan:
    return Plan(
        "p",
        "batch",
        ("intent",),
        "node",
        PositionKey(uid, stock),
        side,
        D(10),
        shares,
        D(fee),
        RULE,
        TradeRule(1, Pricing("value", value=ConstantValue(10.0, "yuan"))),
        (),
        NOW,
        NOW + timedelta(minutes=1),
        "authorized",
        None,
    )


def test_account_freeze_credit_requires_matching_order_and_never_borrows_unit_cash(desk):
    ledger, account, db, facts = desk
    uid = ledger.create_unit(CONFIG).unit_id
    other = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, 4000)
    p = plan(uid)
    with db.write() as tx:
        ledger.reserve(tx, "o", p, account.account_resources(tx))
        assert ledger.get_unit(tx, uid).reserved_cash == D(3006)
        assert ledger.get_unit(tx, uid).occupied_holding_quota == 1
    held = replace(facts.snapshot, account_snapshot_id="frozen", available_cash=D(5994), frozen_cash=D(4006))
    facts.snapshot = held
    reconcile_fixture(account)
    with db.read() as tx:
        assert account.account_resources(tx).available_cash == D(2988)
    facts.snapshot = replace(held, account_snapshot_id="matched", order_freezes=(AccountFreeze("o", D(3006), 0),))
    reconcile_fixture(account)
    with db.write() as tx:
        matched = account.account_resources(tx)
        assert matched.available_cash == D(5994)
        with pytest.raises(Rejected):
            ledger.reserve(tx, "o2", replace(plan(other), plan_id="p2"), matched)
        with pytest.raises(Rejected):
            ledger.reserve(tx, "o3", replace(p, plan_id="p3"), matched)
        ledger.release_remainder(tx, "o")
        assert ledger.get_unit(tx, uid).occupied_holding_quota == 0
        assert ledger.reservations(tx, (uid,))[0].status == "released"


def test_fixed_buy_fees_and_partial_fills(desk):
    ledger, account, db, _ = desk
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, 4000)
    rule = replace(RULE, transfer_fee_rate=D("0.00001"), stamp_tax_rate=D("0.0005"))
    p = replace(plan(uid, fee="6.03"), fee_rule=rule)
    ledger.set_fee_rule(rule)
    with db.write() as tx:
        ledger.reserve(tx, "o", p, account.account_resources(tx))
    ledger.set_fee_rule(replace(rule, minimum_commission=D(50)))
    one = Fill("f1", "o", "ext", NOW.date(), 100, D(900))
    two = Fill("f2", "o", "ext", NOW.date(), 200, D(1900))
    with db.write() as tx:
        ledger.apply_fill(tx, p, one, 0, D(0))
        unit = ledger.get_unit(tx, uid)
        assert (unit.cash, unit.reserved_cash, unit.occupied_holding_quota) == (D("3094.99"), D("2000.82"), 1)
        ledger.apply_fill(tx, p, two, 100, D(900))
        assert ledger.get_unit(tx, uid).cash == D("1194.37")
        assert ledger.reservations(tx, ())[0].status == "consumed"
        assert [lot.remaining_fee for lot in ledger.lots(tx, (uid,))] == [D("5.01"), D("0.62")]
        assert ledger.positions(tx, (uid,))[0].sellable_shares == 0


def test_a_share_fees_round_each_component_before_adding(desk):
    ledger, _, _, _ = desk
    rule = FeeRule(D("0.0000741"), D(5), D("0.00001"), D("0.0005"), D("0.00025"), D(5))
    stock = Security("SH", "600000")
    assert ledger.cumulative_fee(rule, "sell", D(0), stock) == 0
    assert ledger.cumulative_fee(rule, "buy", D(499), stock) == D("5.00")
    assert ledger.cumulative_fee(rule, "sell", D(499), stock) == D("5.25")
    assert ledger.cumulative_fee(rule, "buy", D(500), stock) == D("5.01")
    assert ledger.cumulative_fee(rule, "sell", D(500), stock) == D("5.26")


def test_fifo_after_partial_sale_uses_only_mature_lots_of_original_unit(desk):
    ledger, account, db, facts = desk
    facts.snapshot = replace(facts.snapshot, holdings=(AccountHolding(STOCK, 350, 300),))
    a = ledger.create_unit(CONFIG).unit_id
    b = ledger.create_unit(CONFIG).unit_id
    allocate(
        account,
        a,
        lots=(lot(100, date(2026, 11, 16), 800, 4), lot(100, date(2026, 11, 20), 1200, 8), lot(50, NOW.date(), 600, 4)),
    )
    allocate(account, b, lots=(lot(100, date(2026, 11, 19), 1100, 5),))
    p = plan(a, "sell", shares=200, fee="7")
    with db.write() as tx:
        with pytest.raises(Rejected):
            ledger.reserve(
                tx, "too_many", replace(p, shares=250, estimated_fee=D("7.50")), account.account_resources(tx)
            )
        assert ledger.context(tx, p.position, NOW.date(), None).held_days == 5
        ledger.reserve(tx, "sell", p, account.account_resources(tx))
        assert account.account_resources(tx).holdings[0].sellable_shares == 100
    facts.snapshot = replace(
        facts.snapshot,
        account_snapshot_id="matched",
        holdings=(AccountHolding(STOCK, 350, 100),),
        order_freezes=(AccountFreeze("sell", D(0), 200),),
    )
    reconcile_fixture(account)
    with db.write() as tx:
        assert account.account_resources(tx).holdings[0].sellable_shares == 100
        ledger.apply_fill(tx, p, Fill("sf", "sell", "ext", NOW.date(), 125, D(1500)), 0, D(0))
        assert ledger.get_unit(tx, a).cash == D("1493.50")
        assert ledger.positions(tx, (a,))[0].reserved_shares == 75
        ledger.release_remainder(tx, "sell")
        held = ledger.context(tx, p.position, NOW.date(), D("13.288"))
        assert (held.cost_price, held.earliest_buy_date, held.held_days, held.return_pct) == (
            D("12.08"),
            date(2026, 11, 20),
            1,
            D("0.1"),
        )
        assert [(x.remaining_shares, x.remaining_fee) for x in ledger.lots(tx, (a,))] == [(75, D(6)), (50, D(4))]
        assert ledger.positions(tx, (a,))[0].sellable_shares == 75
        assert ledger.positions(tx, (b,))[0].cost_price == D("11.05")


def test_observed_difference_blocks_affected_unit_across_reopen_without_rewriting_assets(disk_desk):
    ledger, account, db, facts = disk_desk
    a = ledger.create_unit(CONFIG).unit_id
    b = ledger.create_unit(CONFIG).unit_id
    allocate(account, a, lots=(lot(300, date(2026, 11, 20), 3000, 5),))
    allocate(account, b, cash=4000)
    facts.snapshot = replace(facts.snapshot, account_snapshot_id="lost", holdings=(AccountHolding(STOCK, 250, 250),))
    reconcile_fixture(account)
    assert account.latest_unassigned().differences
    reopened_db = replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    reopened = WorkbenchLedger(reopened_db, facts, facts)
    reopened_account = AccountService(reopened_db, reopened, facts)
    wire_fixture_reconciliation(reopened_account, reopened, lambda deadline: facts.account(deadline))
    with db.write() as tx:
        assert reopened.get_unit(tx, a).blockers
        assert not reopened.get_unit(tx, b).blockers
        assert reopened.positions(tx, (a,))[0].shares == 300
        with pytest.raises(Rejected, match="差异"):
            reopened.reserve(tx, "s", plan(a, "sell", shares=100, fee="6"), reopened_account.account_resources(tx))
        reopened.reserve(tx, "b", plan(b, stock=Security("SZ", "000001")), reopened_account.account_resources(tx))
    previous = facts.snapshot
    facts.snapshot = replace(
        previous,
        account_snapshot_id="older",
        received_at=NOW - timedelta(minutes=5),
        holdings=(AccountHolding(STOCK, 300, 300),),
    )
    with pytest.raises(Rejected, match="早于"):
        reconcile_fixture(reopened_account)
    facts.snapshot = replace(previous, account_snapshot_id="reconciled", holdings=(AccountHolding(STOCK, 300, 300),))
    reconcile_fixture(reopened_account)
    assert not reopened_account.latest_unassigned().differences


def test_ownership_cannot_claim_another_units_unposted_buy_or_sell_proceeds(desk):
    ledger, account, db, facts = desk
    trading = ledger.create_unit(CONFIG).unit_id
    other = ledger.create_unit(CONFIG).unit_id
    allocate(account, trading, cash=4000)
    with db.write() as tx:
        ledger.reserve(tx, "buy", plan(trading), account.account_resources(tx))
    facts.snapshot = replace(
        facts.snapshot,
        account_snapshot_id="bought",
        available_cash=D(6994),
        holdings=(AccountHolding(STOCK, 600, 300),),
    )
    with pytest.raises(Rejected, match="原单"):
        allocate(account, other, lots=(lot(300, NOW.date(), 3000, 6),))
    with db.write() as tx:
        ledger.release_remainder(tx, "buy")
    facts.snapshot = replace(
        facts.snapshot, account_snapshot_id="before_sale", holdings=(AccountHolding(STOCK, 300, 300),)
    )
    allocate(account, trading, lots=(lot(300, date(2026, 11, 20), 3000, 6),))
    with db.write() as tx:
        ledger.reserve(
            tx, "sell", replace(plan(trading, "sell", fee="9"), plan_id="selling"), account.account_resources(tx)
        )
    facts.snapshot = replace(facts.snapshot, account_snapshot_id="sold", available_cash=D(9990), holdings=())
    with pytest.raises(Rejected, match="原单"):
        allocate(account, other, cash=5000)


def test_collection_does_not_hold_tx_or_allocate_from_snapshot_crossing_settlement(desk, monkeypatch):
    ledger, account, db, facts = desk
    buyer = ledger.create_unit(CONFIG).unit_id
    other = ledger.create_unit(CONFIG).unit_id
    allocate(account, buyer, cash=4000)
    p = plan(buyer)
    with db.write() as tx:
        ledger.reserve(tx, "o", p, account.account_resources(tx))
    pending = account.preview_allocation(Allocation(unit_id=other, account_snapshot_id="s1", cash=D(5900), lots=()))

    def stale_read(deadline):
        snapshot = facts.snapshot
        with db.write() as tx:
            ledger.apply_fill(tx, p, Fill("f", "o", "ext", NOW.date(), 300, D(3000)), 0, D(0))
        return snapshot

    monkeypatch.setattr(facts, "account", stale_read)
    with pytest.raises(Rejected, match="重新读取"):
        confirm_allocation_fixture(account, pending.allocation_id)
    with db.read() as tx:
        assert ledger.get_unit(tx, other).cash == 0
        assert ledger.get_unit(tx, buyer).cash == 994


def test_collection_adopts_latest_revision_captured_after_settlement(
    desk: tuple[WorkbenchLedger, AccountService, WorkbenchDatabase, Evidence], monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger, account, db, facts = desk
    buyer = ledger.create_unit(CONFIG).unit_id
    allocate(account, buyer, cash=4000)
    p = plan(buyer)
    with db.write() as tx:
        ledger.reserve(tx, "o", p, account.account_resources(tx))

    def current_read(deadline: datetime) -> AccountSnapshot:
        with db.write() as tx:
            ledger.apply_fill(tx, p, Fill("f", "o", "ext", NOW.date(), 300, D(3000)), 0, D(0))
            revision = resource_revision(tx)
        return replace(
            facts.snapshot,
            account_snapshot_id="after_fill",
            resource_revision=revision,
            available_cash=D(6994),
            holdings=(AccountHolding(STOCK, 600, 300),),
        )

    monkeypatch.setattr(facts, "account", current_read)
    snapshot = reconcile_fixture(account)
    assert snapshot.account_snapshot_id == "after_fill"
    assert account.latest_account() == snapshot


def test_management_router_serves_p05_contract_and_paginates_after_filter(desk):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tradedag.http.routes.account import router as account_router
    from tradedag.http.routes.portfolio import router

    ledger, account, _, _ = desk
    app = FastAPI()
    app.state.ledger = ledger
    app.state.account = account
    app.state.coordinator = fixture_orchestrator(account)
    app.include_router(router)
    app.include_router(account_router)
    with TestClient(app) as client:
        prefix = "/api/workbench"
        config = {"environment": "live", "name": "甲", "max_holdings": 1}
        created = client.post(prefix + "/units", json=config).json()
        uid = created["unit_id"]
        assert client.get(prefix + "/units/" + uid).json() == created
        assert client.get(prefix + "/units?limit=1&offset=1").json()["total"] == 1
        snap = reconcile_fixture(account).account_snapshot_id
        assert client.get(prefix + "/account").json()["account_snapshot_id"] == snap
        allocation = {"unit_id": uid, "account_snapshot_id": snap, "cash": "100.00", "lots": []}
        preview = client.post(prefix + "/allocations", json=allocation).json()
        url = prefix + "/allocations/" + preview["allocation_id"] + "/confirm"
        assert client.post(url).json()["status"] == "confirmed"
        assert client.get(prefix + "/units/" + uid).json()["cash"] == "100.00"
        assert client.get(prefix + "/lots", params={"unit_id": uid}).json()["items"] == []
        assert client.get(prefix + "/account/unassigned").json()["cash"] == "9900.00"


def test_selected_holding_outputs_do_not_require_calendar(desk, monkeypatch):
    from unittest.mock import Mock

    from tradedag_sdk.data import InputSpec, Quote, Stamp

    from tests.support.market_fake import configure_batches
    from tradedag.formula.models import Definition, FormulaUse, Output
    from tradedag.formula.service import FormulaService
    from tradedag.kernel.types import Problem
    from tradedag.workflow.trial import run_batch_trial

    ledger, account, db, facts = desk
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, lots=(lot(100, date(2026, 11, 20), 1000, 0),))

    def unknown(*args):
        raise Rejected(Problem("missing_input", "日历未知"))

    monkeypatch.setattr(facts, "held_days", unknown)
    service = FormulaService(db, Mock())
    market = Mock(spec=MarketData)
    configure_batches(market)
    market.quote.return_value = Quote(
        STOCK,
        Stamp("q", NOW, None, NOW.date(), "测试"),
        D(11),
        None,
        None,
        None,
        (),
        (),
        None,
        None,
        None,
        None,
        None,
        (),
    )
    definition = Definition(
        "f",
        "持仓",
        "成本:持仓成本价;收益:持仓收益率;日数:持有交易日数;",
        (),
        tuple(Output(k, "number") for k in ("成本", "收益", "日数")),
    )

    def trial(output):
        use = FormulaUse("f", (output,), {}, InputSpec("day", "none", False, 1))
        outcome = run_batch_trial(
            service,
            None,
            market,
            ledger,
            facts,
            mode="holding",
            positions=(PositionKey(uid, STOCK),),
            definition=definition,
            use=use,
        )
        (item,) = outcome.items
        if item.problem is not None:
            raise Rejected(item.problem)
        return item.outputs[output]

    assert trial("成本") == 10
    market.quote.assert_not_called()
    assert trial("收益") == pytest.approx(0.1)
    with pytest.raises(Rejected, match="日历未知"):
        trial("日数")


@pytest.mark.parametrize(
    ("sec", "allowed"),
    [
        (Security("SH", "689009"), False),
        (Security("SH", "510301"), False),
        (Security("SH", "508000"), False),
        (Security("SZ", "200001"), False),
        (Security("SH", "110001"), False),
        (Security("SH", "510300"), True),
        (Security("SZ", "159915"), True),
        (Security("SH", "688001"), True),
        (Security("SZ", "300001"), True),
    ],
)
def test_account_asset_not_necessarily_eligible_for_allocation(desk, sec, allowed):
    ledger, account, _, facts = desk
    facts.snapshot = replace(facts.snapshot, holdings=(AccountHolding(sec, 100, 100),))
    reconcile_fixture(account)
    assert account.latest_unassigned().holdings == facts.snapshot.holdings
    uid = ledger.create_unit(CONFIG).unit_id
    item = lot(100, date(2026, 11, 20), 1000, 0).model_copy(update={"security": sec})
    if allowed:
        allocate(account, uid, lots=(item,))
        assert not account.latest_unassigned().holdings
    else:
        with pytest.raises(Rejected):
            allocate(account, uid, lots=(item,))


def test_return_unit_cash_allows_unreserved_cash_even_while_cash_blocked(desk):
    ledger, account, db, _facts = desk
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, cash=8000)
    with db.write() as tx:
        ledger.reserve(tx, "ord-1", plan(uid), account.account_resources(tx))
        account.upsert_blocker(tx, AccountResourceIssue("cash", None, "现金亏空待恢复"))
        before_rev = resource_revision(tx)

    with pytest.raises(Rejected, match="未预占"):
        ledger.return_unit_cash(uid, D("4994.01"))
    with pytest.raises(Rejected, match="精确到分"):
        ledger.return_unit_cash(uid, D("0.001"))
    with pytest.raises(Rejected, match="大于零"):
        ledger.return_unit_cash(uid, D(0))

    updated = ledger.return_unit_cash(uid, D("1000.50"))
    assert updated.cash == D("6999.50")
    assert updated.reserved_cash == D(3006)
    with db.read() as tx:
        assert resource_revision(tx) > before_rev
        assert PortfolioStore().get_external_cash(tx) == D("3000.50")
    assert account.latest_unassigned().cash == D("3000.50")

    archived = ledger.create_unit(replace(CONFIG, name="归档"))
    ledger.archive_unit(archived.unit_id)
    with pytest.raises(Rejected, match="归档"):
        ledger.return_unit_cash(archived.unit_id, D(10))


def test_sync_unassigned_cash_updates_only_unassigned_and_records_delta(desk):
    ledger, account, db, facts = desk
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, cash=6000)
    synced_snapshot = replace(
        facts.snapshot,
        account_snapshot_id="s-sync",
        available_cash=D("9999.98"),
        frozen_cash=D(0),
    )
    with db.write() as tx:
        sync = ledger.sync_unassigned_cash(tx, synced_snapshot, NOW)
        assert sync is not None
        assert sync.previous_unassigned_cash == D(4000)
        assert sync.measured_total_cash == D("9999.98")
        assert sync.unassigned_cash == D("3999.98")
        assert sync.delta == D("-0.02")
        assert sync.account_snapshot_id == "s-sync"
        assert sync.synced_at == NOW
        assert ledger.get_unit(tx, uid).cash == D(6000)
        assert PortfolioStore().get_external_cash(tx) == D("3999.98")
        assert account.account_resources(tx).cash_sync == sync

    deficit_snapshot = replace(
        facts.snapshot,
        account_snapshot_id="s-deficit",
        available_cash=D("5999.98"),
        frozen_cash=D(0),
    )
    with db.write() as tx:
        assert ledger.sync_unassigned_cash(tx, deficit_snapshot, NOW) is None
        assert PortfolioStore().get_external_cash(tx) == D("3999.98")


def test_live_etf_sell_consumes_mature_then_same_day_fifo_offline_while_stock_and_sim_stay_strict(
    desk: LedgerDesk,
) -> None:
    ledger, account, db, facts = desk
    etf = Security("SH", "513050")
    facts.snapshot = AccountSnapshot(
        "s-etf",
        NOW,
        D(10000),
        (AccountHolding(etf, 100, 100), AccountHolding(STOCK, 100, 100)),
        D(0),
        0,
    )
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(
        account,
        uid,
        cash=5000,
        lots=(AllocateLot(security=etf, shares=100, amount=D(100), fee=D(5), bought=date(2026, 11, 20)),),
    )
    buy1 = replace(
        plan(uid, "buy", shares=100, fee="5", stock=etf),
        plan_id="p-etf-b1",
        limit_price=D("1.200"),
        same_day_sellable=False,
    )
    buy2 = replace(
        plan(uid, "buy", shares=100, fee="5", stock=etf),
        plan_id="p-etf-b2",
        limit_price=D("1.300"),
        same_day_sellable=False,
    )
    sell_etf = replace(
        plan(uid, "sell", shares=250, fee="5", stock=etf),
        plan_id="p-etf-s1",
        limit_price=D("1.400"),
    )
    store = PortfolioStore()
    with db.write() as tx:
        ledger.reserve(tx, "o-etf-b1", buy1, account.account_resources(tx))
        ledger.apply_fill(tx, buy1, Fill("f-etf-b1", "o-etf-b1", "e1", NOW.date(), 100, D(120)), 0, D(0))
        ledger.reserve(tx, "o-etf-b2", buy2, account.account_resources(tx))
        ledger.apply_fill(tx, buy2, Fill("f-etf-b2", "o-etf-b2", "e2", NOW.date(), 100, D(130)), 0, D(0))
        store.create_reservation(
            tx,
            Reservation("r-etf-s1", "o-etf-s1", PositionKey(uid, etf), D(0), 250, "active"),
            sell_etf,
        )
        ledger.apply_fill(tx, sell_etf, Fill("f-etf-s1", "o-etf-s1", "e3", NOW.date(), 250, D(350)), 0, D(0))
        remaining = [item for item in ledger.lots(tx, (uid,)) if item.position.security == etf]
        assert len(remaining) == 1
        assert remaining[0].fill_id == "f-etf-b2"
        assert remaining[0].remaining_shares == 50
        assert remaining[0].remaining_amount == D(65)
        assert remaining[0].remaining_fee == D("2.50")

    stock_buy = replace(plan(uid, "buy", shares=100, fee="5", stock=STOCK), plan_id="p-stk-b1")
    stock_sell = replace(plan(uid, "sell", shares=100, fee="5", stock=STOCK), plan_id="p-stk-s1")
    with db.write() as tx:
        ledger.reserve(tx, "o-stk-b1", stock_buy, account.account_resources(tx))
        ledger.apply_fill(tx, stock_buy, Fill("f-stk-b1", "o-stk-b1", "e4", NOW.date(), 100, D(1000)), 0, D(0))
        store.create_reservation(
            tx,
            Reservation("r-stk-s1", "o-stk-s1", PositionKey(uid, STOCK), D(0), 100, "active"),
            stock_sell,
        )
    with pytest.raises(Rejected, match="可卖批次"), db.write() as tx:
        ledger.apply_fill(tx, stock_sell, Fill("f-stk-s1", "o-stk-s1", "e5", NOW.date(), 100, D(1000)), 0, D(0))

    sim = ledger.create_unit(replace(CONFIG, name="模拟"), environment="simulated", initial_cash=D(10000))
    assert sim.cycle_id is not None
    sim_buy = replace(
        plan(sim.unit_id, "buy", shares=100, fee="5", stock=etf),
        plan_id="p-sim-b1",
        limit_price=D("1.200"),
        environment="simulated",
        cycle_id=sim.cycle_id,
        same_day_sellable=False,
    )
    sim_sell = replace(
        plan(sim.unit_id, "sell", shares=100, fee="5", stock=etf),
        plan_id="p-sim-s1",
        limit_price=D("1.300"),
        environment="simulated",
        cycle_id=sim.cycle_id,
    )
    with db.write() as tx:
        ledger.reserve(tx, "o-sim-b1", sim_buy, None)
        ledger.apply_fill(tx, sim_buy, Fill("f-sim-b1", "o-sim-b1", "e6", NOW.date(), 100, D(120)), 0, D(0))
        store.create_reservation(
            tx,
            Reservation("r-sim-s1", "o-sim-s1", PositionKey(sim.unit_id, etf), D(0), 100, "active"),
            sim_sell,
        )
    with pytest.raises(Rejected, match="可卖批次"), db.write() as tx:
        ledger.apply_fill(tx, sim_sell, Fill("f-sim-s1", "o-sim-s1", "e7", NOW.date(), 100, D(130)), 0, D(0))


def test_same_day_etf_allocation_matches_unsellable_and_sellable_buckets_while_stock_stays_strict(
    desk: LedgerDesk,
) -> None:
    ledger, account, db, facts = desk
    t0_etf = Security("SH", "513050")
    t1_etf = Security("SH", "510300")
    straddle_etf = Security("SZ", "159915")
    facts.snapshot = AccountSnapshot(
        "s-alloc-etf",
        NOW,
        D(10000),
        (
            AccountHolding(t0_etf, 300, 300),
            AccountHolding(t1_etf, 200, 0),
            AccountHolding(straddle_etf, 500, 300),
            AccountHolding(STOCK, 300, 300),
        ),
        D(0),
        0,
    )
    uid = ledger.create_unit(replace(CONFIG, max_holdings=5)).unit_id
    allocate(
        account,
        uid,
        lots=(
            AllocateLot(security=t0_etf, shares=300, amount=D(360), fee=D(5), bought=NOW.date()),
            AllocateLot(security=t1_etf, shares=200, amount=D(800), fee=D(5), bought=NOW.date()),
            AllocateLot(
                security=straddle_etf,
                shares=400,
                amount=D("480.01"),
                fee=D("5.01"),
                bought=NOW.date(),
            ),
        ),
    )
    with db.read() as tx:
        lots_by_sec = {
            sec: [item for item in ledger.lots(tx, (uid,)) if item.position.security == sec]
            for sec in (t0_etf, t1_etf, straddle_etf)
        }
        assert [(item.remaining_shares, item.same_day_sellable) for item in lots_by_sec[t0_etf]] == [(300, True)]
        assert [(item.remaining_shares, item.same_day_sellable) for item in lots_by_sec[t1_etf]] == [(200, False)]
        assert [
            (item.remaining_shares, item.same_day_sellable, item.remaining_amount, item.remaining_fee)
            for item in lots_by_sec[straddle_etf]
        ] == [
            (200, False, D("240.01"), D("2.51")),
            (200, True, D("240.00"), D("2.50")),
        ]
        positions = {p.position.security: p for p in ledger.positions(tx, (uid,))}
        assert (positions[t0_etf].shares, positions[t0_etf].sellable_shares) == (300, 300)
        assert (positions[t1_etf].shares, positions[t1_etf].sellable_shares) == (200, 0)
        assert (positions[straddle_etf].shares, positions[straddle_etf].sellable_shares) == (400, 200)

    unassigned = {h.security: h for h in account.latest_unassigned().holdings}
    assert t0_etf not in unassigned
    assert t1_etf not in unassigned
    assert (unassigned[straddle_etf].shares, unassigned[straddle_etf].sellable_shares) == (100, 100)

    with pytest.raises(Rejected, match="未分配持仓或可卖量"):
        allocate(
            account,
            uid,
            lots=(AllocateLot(security=STOCK, shares=100, amount=D(1000), fee=D(5), bought=NOW.date()),),
        )

    other = ledger.create_unit(replace(CONFIG, name="乙", max_holdings=5)).unit_id
    facts.snapshot = replace(
        facts.snapshot,
        account_snapshot_id="s-alloc-hist",
        holdings=(
            *facts.snapshot.holdings,
            AccountHolding(Security("SH", "510500"), 300, 100),
        ),
    )
    reconcile_fixture(account)
    with pytest.raises(Rejected, match="未分配持仓或可卖量"):
        allocate(
            account,
            other,
            lots=(
                AllocateLot(
                    security=Security("SH", "510500"),
                    shares=200,
                    amount=D(1000),
                    fee=D(5),
                    bought=date(2026, 11, 20),
                ),
            ),
        )
