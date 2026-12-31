from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import Any, cast
from weakref import WeakKeyDictionary

import pytest
from tradedag_sdk import Security
from tradedag_sdk.types import PositionKey, Problem, Rejected, Side

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import ReadTx, TransactionError, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.market.models import MarketData
from tradedag.platform.db import WorkbenchDatabase, resource_revision
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import AccountService, WorkbenchLedger
from tradedag.trading.ledger._sql import PORTFOLIO_SCHEMA, PortfolioStore
from tradedag.trading.models import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountSnapshot,
    AllocateLot,
    Allocation,
    AllocationView,
    ExternalFill,
    ExternalOrderRef,
    FeeRule,
    Fill,
    Order,
    Plan,
    ReconciliationCheck,
    ReconciliationChecks,
    TerminalOrderEvidence,
    UnitConfig,
    difference_blocker,
)
from tradedag.workflow.models import Pricing, TradeRule

NOW = datetime(2026, 11, 23, 10, tzinfo=timezone(timedelta(hours=8)))
STOCK = Security("SH", "600000")
CONFIG = UnitConfig("测试单元", 2)
RULE = FeeRule(D("0.002"), D(5), D(0), D("0.001"), D("0.00025"), D(5))
EXPECTED_PORTFOLIO_TABLES = (
    "wb_unit",
    "wb_cycle",
    "wb_adjustment",
    "wb_lot",
    "wb_reservation",
    "wb_posting",
    "wb_fee_rule",
    "wb_difference",
    "wb_allocation",
    "wb_external_cash",
    "wb_external_lot",
    "wb_external_fill",
    "wb_external_order",
    "wb_cash_sync",
    "wb_day_start_position",
)


class _Evidence:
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
        return 0.0

    def trading_day(self, day: date) -> str:
        return "open" if day.weekday() < 5 else "closed"

    def held_days(self, bought: date, as_of: date) -> int:
        return sum((bought + timedelta(days=i)).weekday() < 5 for i in range(1, (as_of - bought).days + 1))


class _FixtureAccountOrchestrator:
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

    def confirm_allocation(self, allocation_id: str) -> AllocationView:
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


_FIXTURE_ORCHESTRATORS: WeakKeyDictionary[AccountService, _FixtureAccountOrchestrator] = WeakKeyDictionary()


def _wire_fixture_reconciliation(
    account: AccountService,
    ledger: WorkbenchLedger,
    read_account: Callable[[datetime], AccountSnapshot],
) -> _FixtureAccountOrchestrator:
    orchestrator = _FixtureAccountOrchestrator(account, ledger, read_account)
    _FIXTURE_ORCHESTRATORS[account] = orchestrator
    return orchestrator


def _reconcile_fixture(account: AccountService) -> AccountSnapshot:
    result = _FIXTURE_ORCHESTRATORS[account].refresh_account()
    assert result.snapshot is not None
    return result.snapshot


def _confirm_allocation_fixture(account: AccountService, allocation_id: str) -> AllocationView:
    return _FIXTURE_ORCHESTRATORS[account].confirm_allocation(allocation_id)


def _allocate(
    account: AccountService, uid: str, cash: int | str | D = 0, lots: tuple[AllocateLot, ...] = ()
) -> AllocationView:
    snapshot = _reconcile_fixture(account)
    preview = account.preview_allocation(
        Allocation(unit_id=uid, account_snapshot_id=snapshot.account_snapshot_id, cash=D(cash), lots=lots)
    )
    return _confirm_allocation_fixture(account, preview.allocation_id)


def _plan(uid: str, side: Side, shares: int = 300, price: str = "10", fee: str = "5") -> Plan:
    rule = FeeRule(D("0.002"), D(5), D(0), D("0.001"), D("0.00025"), D(5))
    return Plan(
        "p",
        "b",
        ("i",),
        "n",
        PositionKey(uid, STOCK),
        side,
        D(price),
        shares,
        D(fee),
        rule,
        TradeRule(1, Pricing("value", value=ConstantValue(float(price), "yuan"))),
        (),
        NOW,
        NOW + timedelta(minutes=5),
        "authorized",
        None,
    )


def _make_ledger(
    *,
    store: PortfolioStore | None = None,
    on_change: list[tuple[ChangeTopic, ...]] | None = None,
) -> tuple[WorkbenchLedger, AccountService, MemoryUnitOfWork, _Evidence]:
    uow = MemoryUnitOfWork(on_change=on_change.append if on_change is not None else None)
    facts = _Evidence(uow)
    ledger = WorkbenchLedger(uow, cast(MarketData, facts), facts, store=store)
    account = AccountService(uow, ledger, facts)
    _wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))
    return ledger, account, uow, facts


def _manual_fill(
    contract: str,
    fill_id: str,
    side: Side,
    shares: int,
    amount: D,
    *,
    day: date | None = None,
) -> ExternalFill:
    d = day or NOW.date()
    return ExternalFill(
        ExternalOrderRef("test", d, contract),
        d,
        fill_id,
        STOCK,
        side,
        shares,
        amount,
        NOW,
    )


def test_portfolio_schema_is_registered_and_owns_all_ledger_tables() -> None:
    assert PORTFOLIO_SCHEMA in ALL_SCHEMA_COMPONENTS
    assert PORTFOLIO_SCHEMA.tables == EXPECTED_PORTFOLIO_TABLES
    assert tuple(trigger.table for trigger in PORTFOLIO_SCHEMA.resource_triggers) == (
        "wb_posting",
        "wb_reservation",
        "wb_allocation",
    )
    assert {rule.table for rule in PORTFOLIO_SCHEMA.change_rules} == set(EXPECTED_PORTFOLIO_TABLES)
    assert all(rule.topics == ("account",) for rule in PORTFOLIO_SCHEMA.change_rules)


def test_portfolio_store_enforces_tx_contract_and_stores_allocation_without_account_join() -> None:
    uow = MemoryUnitOfWork()
    store = PortfolioStore()
    try:
        with uow.read() as rtx, pytest.raises(TransactionError):
            store.create_unit(cast(WriteTx, rtx), "u1", CONFIG)
        with pytest.raises(TransactionError):
            store.list_units(rtx)

        preview = AllocationView(
            allocation_id="alloc-1",
            allocation=Allocation(
                unit_id="u1", account_snapshot_id="snap-not-in-wb-account", cash=D("500.00"), lots=()
            ),
            snapshot_received_at=NOW,
            status="preview",
        )
        with uow.write() as tx:
            store.create_unit(tx, "u1", CONFIG)
            store.create_allocation_preview(tx, preview)
            assert store.get_allocation(tx, "alloc-1") == preview
        with pytest.raises(TransactionError):
            store.create_unit(tx, "u2", CONFIG)
    finally:
        uow.close()


def test_ledger_exposes_same_tx_account_and_execution_facts() -> None:
    ledger, account, uow, facts = _make_ledger()
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        _allocate(
            account,
            uid,
            cash=4000,
            lots=(AllocateLot(security=STOCK, shares=200, bought=date(2026, 11, 20), amount=D(2000), fee=D(5)),),
        )
        p = _plan(uid, "sell", shares=100, fee="6")
        with uow.write() as tx:
            ledger.reserve(tx, "ord-sell", p, account.account_resources(tx))

        with uow.read() as tx:
            total_cash, holdings = ledger.account_book(tx, NOW.date())
            assert total_cash == D(10000)
            assert holdings[STOCK] == AccountHolding(STOCK, 300, 300)
            active = ledger.active_reservations(tx)
            assert len(active) == 1 and active[0].order_id == "ord-sell"
            assert ledger.active_reservations(tx, exclude_order_id="ord-sell") == ()
            assert ledger.latest_cash_sync(tx) is None

            explicit_account = account.account_resources(tx, exclude_order_id="ord-sell")
            assert ledger.check_reserved_submission(tx, "ord-sell", p, explicit_account) == explicit_account

        shortfall_snap = replace(
            facts.snapshot, account_snapshot_id="s-short", holdings=(AccountHolding(STOCK, 150, 150),)
        )
        with uow.write() as tx:
            ledger.replace_unit_differences(tx, shortfall_snap)
            assert any(b.code == "holding_shortfall" for b in ledger.get_unit(tx, uid).blockers)
    finally:
        uow.close()


def test_fault_injection_rolls_back_fill_settlement_and_allocation_without_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []

    class FaultyStore(PortfolioStore):
        fail_fill = False
        fail_confirm = False

        def record_fill_settlement(self, tx: WriteTx, **kwargs: Any) -> None:
            super().record_fill_settlement(tx, **kwargs)
            if self.fail_fill:
                raise RuntimeError("成交落盘后接口级故障")

        def apply_allocation_confirmation(self, tx: WriteTx, **kwargs: Any) -> None:
            super().apply_allocation_confirmation(tx, **kwargs)
            if self.fail_confirm:
                raise RuntimeError("归属确认后接口级故障")

    store = FaultyStore()
    ledger, account, uow, _facts = _make_ledger(store=store, on_change=published)
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        snap_id = _reconcile_fixture(account).account_snapshot_id
        preview = account.preview_allocation(
            Allocation(unit_id=uid, account_snapshot_id=snap_id, cash=D(4000), lots=())
        )
        with uow.read() as tx:
            rev_before_confirm = resource_revision(tx)
        published.clear()

        store.fail_confirm = True
        with pytest.raises(RuntimeError, match="归属确认后接口级故障"):
            _confirm_allocation_fixture(account, preview.allocation_id)
        store.fail_confirm = False

        with uow.read() as tx:
            assert ledger.get_unit(tx, uid).cash == D(0)
            saved = store.get_allocation(tx, preview.allocation_id)
            assert saved is not None and saved.status == "preview"
            assert resource_revision(tx) == rev_before_confirm

        confirmed = _confirm_allocation_fixture(account, preview.allocation_id)
        assert confirmed.status == "confirmed"
        with uow.read() as tx:
            assert resource_revision(tx) == rev_before_confirm + 1

        p = _plan(uid, "buy", shares=300, fee="6")
        with uow.write() as tx:
            ledger.reserve(tx, "ord-buy", p, account.account_resources(tx))
            rev_before_fill = resource_revision(tx)
        published.clear()

        store.fail_fill = True
        fill = Fill("f-buy-1", "ord-buy", "ext-1", NOW.date(), 300, D(3000))
        with pytest.raises(RuntimeError, match="成交落盘后接口级故障"), uow.write() as tx:
            ledger.apply_fill(tx, p, fill, 0, D(0))
        store.fail_fill = False

        assert published == []
        with uow.read() as tx:
            unit = ledger.get_unit(tx, uid)
            assert (unit.cash, unit.reserved_cash) == (D(4000), D(3006))
            assert ledger.lots(tx, (uid,)) == ()
            assert ledger.reservations(tx, (uid,))[0].status == "active"
            assert resource_revision(tx) == rev_before_fill

        with uow.write() as tx:
            ledger.apply_fill(tx, p, fill, 0, D(0))
            assert resource_revision(tx) > rev_before_fill
        assert published == [("account",)]
    finally:
        uow.close()


def test_external_fill_duplicate_and_cash_shortfall_rollback_revert_cash_lots_revision_and_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    store = PortfolioStore()
    ledger, account, uow, facts = _make_ledger(store=store, on_change=published)
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        _allocate(account, uid, cash=6000)
        ledger.set_fee_rule(RULE)
        with uow.read() as tx:
            rev_before = resource_revision(tx)
            ext_cash_before = store.get_external_cash(tx)
            assert ext_cash_before == D(4000)
        published.clear()

        manual_buy = _manual_fill("m-001", "ef-1", "buy", 100, D(1000))
        shortfall_snapshot = replace(
            facts.snapshot,
            account_snapshot_id="s-shortfall",
            available_cash=D(4500),
            frozen_cash=D(0),
        )
        with pytest.raises(Rejected, match="现金亏空"), uow.write() as tx:
            ledger.stage_external_cash_for_fills(tx, (manual_buy,), D(4500))
            ledger.apply_external_fill(tx, manual_buy)
            assert resource_revision(tx) > rev_before
            shortfall = ledger.cash_shortfall(tx, shortfall_snapshot)
            assert shortfall == (D(4500), D(4995))
            raise Rejected(Problem("blocked", "现金亏空"))

        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_before
            assert store.get_external_cash(tx) == ext_cash_before
            assert ledger.get_unit(tx, uid).cash == D(6000)
            assert ledger.external_trades(tx) == ()
            total_cash, holdings = ledger.account_book(tx, NOW.date())
            assert total_cash == D(10000)
            assert holdings[STOCK].shares == 300

        with uow.write() as tx:
            ledger.apply_external_fill(tx, manual_buy)
            rev_after_first = resource_revision(tx)
        assert published == [("account",)]
        published.clear()

        with pytest.raises(sqlite3.IntegrityError), uow.write() as tx:
            ledger.apply_external_fill(tx, manual_buy)

        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_after_first
            assert len(ledger.external_trades(tx)) == 1
            assert store.get_external_cash(tx) == D(2995)

        manual_sell = _manual_fill("m-002", "ef-2", "sell", 100, D(1000))
        with uow.write() as tx:
            with pytest.raises(ValueError), tx.savepoint("revert_external_sell"):
                ledger.apply_external_fill(tx, manual_sell)
                assert resource_revision(tx) > rev_after_first
                raise ValueError("回滚人工卖出")
            assert resource_revision(tx) == rev_after_first
        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_after_first
            assert len(ledger.external_trades(tx)) == 1
            assert store.get_external_cash(tx) == D(2995)
    finally:
        uow.close()


def test_noop_writes_do_not_bump_revision_or_emit_spurious_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    ledger, account, uow, facts = _make_ledger(on_change=published)
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        ledger.set_fee_rule(RULE)
        _allocate(account, uid, cash=4000)
        p = _plan(uid, "buy", shares=100, fee="5")
        with uow.write() as tx:
            ledger.reserve(tx, "ord-1", p, account.account_resources(tx))
            ledger.release_remainder(tx, "ord-1")
            rev = resource_revision(tx)
        published.clear()

        zero_snap = replace(facts.snapshot, account_snapshot_id="s-zero", available_cash=D(10000), frozen_cash=D(0))
        ledger.edit_unit(uid, CONFIG)
        ledger.set_fee_rule(RULE)
        with uow.write() as tx:
            ledger.release_remainder(tx, "ord-1")
            sync = ledger.sync_unassigned_cash(tx, zero_snap, NOW, record_zero=False)
            assert sync is not None and sync.delta == D(0)
            assert resource_revision(tx) == rev
        assert published == []
    finally:
        uow.close()


def test_replace_unit_differences_with_identical_set_emits_zero_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = PortfolioStore()
    try:
        with uow.write() as tx:
            store.create_unit(tx, "u1", CONFIG)
            store.create_unit(tx, "u2", CONFIG)
        published.clear()

        diff_cash = difference_blocker("cash_deficit", None)
        diff_sec = difference_blocker("holding_shortfall", STOCK)
        with uow.write() as tx:
            store.replace_unit_differences(tx, {"u1": (diff_cash, diff_sec), "u2": (diff_sec,)})
        assert published == [("account",)]
        published.clear()

        with uow.write() as tx:
            store.replace_unit_differences(tx, {"u2": (diff_sec,), "u1": (diff_sec, diff_cash, diff_sec)})
        assert published == []

        with uow.write() as tx:
            store.replace_unit_differences(tx, {"u1": (diff_cash,)})
        assert published == [("account",)]
        published.clear()

        with uow.write() as tx:
            store.replace_unit_differences(tx, {"u1": (diff_cash,)})
        assert published == []
    finally:
        uow.close()


def test_allocation_snapshot_received_at_persists_across_disk_reopen(tmp_path: Path) -> None:
    db = replace(
        WorkbenchDatabase.initialize(tmp_path / "portfolio_reopen", components=ALL_SCHEMA_COMPONENTS),
        synchronous="OFF",
    )
    facts = _Evidence(db)
    store = PortfolioStore()
    ledger = WorkbenchLedger(db, cast(MarketData, facts), facts, store=store)
    account = AccountService(db, ledger, facts)
    _wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))

    uid = ledger.create_unit(CONFIG).unit_id
    snap = _reconcile_fixture(account)
    preview = account.preview_allocation(
        Allocation(unit_id=uid, account_snapshot_id=snap.account_snapshot_id, cash=D(500), lots=())
    )
    assert preview.snapshot_received_at == snap.received_at

    reopened_db = replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    reopened_ledger = WorkbenchLedger(reopened_db, cast(MarketData, facts), facts, store=store)
    reopened_account = AccountService(reopened_db, reopened_ledger, facts)
    _wire_fixture_reconciliation(reopened_account, reopened_ledger, lambda deadline: facts.account(deadline))
    confirmed = _confirm_allocation_fixture(reopened_account, preview.allocation_id)
    assert confirmed.status == "confirmed"
    assert confirmed.snapshot_received_at == snap.received_at
    with reopened_db.read() as tx:
        assert reopened_ledger.get_unit(tx, uid).cash == D(500)
        assert store.get_allocation(tx, preview.allocation_id) == confirmed
