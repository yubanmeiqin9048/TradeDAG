from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from contracts.common import PositionKey, Rejected, Security
from contracts.execution import Fill
from contracts.ledger import AccountHolding, AccountSnapshot, ExternalFill, ExternalOrderRef, Reservation
from contracts.workbench import AllocateLot
from storage.portfolio import PortfolioStore
from tests.test_ledger import (
    CONFIG,
    NOW,
    RULE,
    STOCK,
    LedgerDesk,
    allocate,
    lot,
    plan,
)
from tests.test_ledger import desk as ledger_desk

desk = ledger_desk


def test_manual_sale_splits_units(desk) -> None:
    ledger, account, db, facts = desk
    a = ledger.create_unit(CONFIG).unit_id
    b = ledger.create_unit(CONFIG).unit_id
    allocate(account, a, lots=(lot(150, date(2026, 11, 20), 1500, 0),))
    allocate(account, b, lots=(lot(150, date(2026, 11, 20), 1500, 0),))
    ledger.set_fee_rule(RULE)
    fill = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "manual"),
        NOW.date(),
        "f1",
        Security("SH", STOCK.code),
        "sell",
        100,
        D(1000),
        NOW,
    )
    snapshot = facts.snapshot
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
        ledger.apply_external_fill(tx, fill)
        assert [p.shares for p in ledger.positions(tx, ())] == [100, 100]
        assert [u.cash for u in ledger.units(tx, ())] == [D(497), D(497)]


def test_manual_buy_spends_unassigned_then_unreserved_cash(desk) -> None:
    ledger, account, db, facts = desk
    a = ledger.create_unit(CONFIG).unit_id
    b = ledger.create_unit(CONFIG).unit_id
    allocate(account, a, cash=6000)
    allocate(account, b, cash=3000)
    ledger.set_fee_rule(RULE)
    fill = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "m"),
        NOW.date(),
        "f",
        Security("SH", STOCK.code),
        "buy",
        300,
        D(3000),
        NOW,
    )
    snapshot = facts.snapshot
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
        ledger.reserve(tx, "pending", plan(a), account.account_resources(tx))
        result = ledger.apply_external_fill(tx, fill)
        assert sum(x.amount for x in result) == 3000
        assert sum(x.calculated_fee for x in result) == 6
        assert sum(x.cash_delta for x in result) == -3006
        assert sum(ledger.get_unit(tx, uid).cash for uid in (a, b)) == 6994
        assert ledger.get_unit(tx, a).cash >= ledger.get_unit(tx, a).reserved_cash
        assert ledger.positions(tx, ()) == ()


def test_historical_sale_cannot_use_lot_immature_on_fill_day(desk) -> None:
    ledger, account, db, facts = desk
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, lots=(lot(300, date(2026, 11, 20), 3000, 0),))
    ledger.set_fee_rule(RULE)
    fill = ExternalFill(
        ExternalOrderRef("test", date(2026, 11, 20), "m"),
        date(2026, 11, 20),
        "f",
        Security("SH", STOCK.code),
        "sell",
        100,
        D(1000),
        NOW.replace(day=20),
    )
    snapshot = facts.snapshot
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
    with pytest.raises(Rejected, match="不可卖"), db.write() as tx:
        ledger.apply_external_fill(tx, fill)
    with db.read() as tx:
        assert ledger.positions(tx, ())[0].shares == 300


def test_order_crossing_baseline_does_not_charge_minimum_twice(desk) -> None:
    ledger, _account, db, facts = desk
    ledger.set_fee_rule(RULE)
    before = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "same"),
        NOW.date(),
        "before",
        Security("SH", STOCK.code),
        "buy",
        100,
        D(1000),
        NOW,
    )
    snapshot = facts.snapshot
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
        ledger.establish_external_fees(tx, (before,))
        allocation = ledger.apply_external_fill(tx, replace(before, fill_id="after"))
        assert sum(a.calculated_fee for a in allocation) == 0
        assert sum(a.cash_delta for a in allocation) == -1000


def test_frozen_unassigned_shares_remain_mature_at_baseline(desk) -> None:
    ledger, account, db, facts = desk
    uid = ledger.create_unit(CONFIG).unit_id
    allocate(account, uid, lots=(lot(100, date(2026, 11, 20), 1000, 0),))
    ledger.set_fee_rule(RULE)
    snapshot = replace(facts.snapshot, holdings=(AccountHolding(STOCK, 200, 100, 100),))
    fill = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "frozen"),
        NOW.date(),
        "frozen-fill",
        Security("SH", STOCK.code),
        "sell",
        100,
        D(1000),
        NOW,
    )
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
        allocation = ledger.apply_external_fill(tx, fill)
        assert next(a.shares for a in allocation if a.unit_id == "") == 100
        assert ledger.positions(tx, (uid,))[0].shares == 100
        assert ledger.get_unit(tx, uid).cash == 0
        assert ledger.external_trades(tx)[0].allocations == allocation


def test_manual_fills_cash_delta_computes_cumulative_rule_fees_without_mutating_ledger(desk) -> None:
    ledger, _account, db, _facts = desk
    ledger.set_fee_rule(RULE)
    buy_a = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "m-buy"),
        NOW.date(),
        "f1",
        Security("SH", STOCK.code),
        "buy",
        100,
        D(1000),
        NOW,
    )
    buy_b = replace(buy_a, fill_id="f2", quantity=200, amount=D(2000))
    sell = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "m-sell"),
        NOW.date(),
        "f3",
        Security("SH", STOCK.code),
        "sell",
        100,
        D(1000),
        NOW,
    )
    with db.read() as tx:
        delta = ledger.manual_fills_cash_delta(tx, (buy_a, buy_b, sell))
        assert delta == -(D(3000) + D(6)) + (D(1000) - D(6))
        portfolio_store = PortfolioStore()
        assert portfolio_store.get_external_order_fee_state(tx, buy_a.reference) is None
        assert portfolio_store.get_external_order_fee_state(tx, sell.reference) is None


def test_manual_etf_sell_consumes_unassigned_mature_then_same_day_fifo_offline(desk: LedgerDesk) -> None:
    ledger, _account, db, _facts = desk
    etf = Security("SH", "513050")
    ledger.set_fee_rule(RULE)
    snapshot = AccountSnapshot("s-etf", NOW, D(10000), (AccountHolding(etf, 100, 100),), D(0), 0)
    buy_same_day = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "etf-buy"),
        NOW.date(),
        "f-buy",
        etf,
        "buy",
        200,
        D(240),
        NOW,
    )
    sell_same_day = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "etf-sell"),
        NOW.date(),
        "f-sell",
        etf,
        "sell",
        250,
        D(325),
        NOW,
    )
    store = PortfolioStore()
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
        ledger.apply_external_fill(tx, buy_same_day)
        allocations = ledger.apply_external_fill(tx, sell_same_day)
        assert allocations == (next(a for a in allocations if a.unit_id == ""),)
        assert allocations[0].shares == 250
        assert allocations[0].calculated_fee == D(5)
        assert allocations[0].cash_delta == D(320)
        assert store.list_external_lots_for_consumption(tx, etf, NOW.date(), mature=True) == ()
        remaining = store.list_external_lots_for_consumption(tx, etf, NOW.date(), mature=False)
        assert len(remaining) == 1
        assert remaining[0].bought == NOW.date()
        assert remaining[0].shares == 50


def test_manual_etf_sell_prioritizes_mature_lots_then_same_day_respecting_reservations(desk: LedgerDesk) -> None:
    ledger, account, db, facts = desk
    etf = Security("SH", "513050")
    ledger.set_fee_rule(RULE)
    facts.snapshot = AccountSnapshot("s-etf-u", NOW, D(20000), (AccountHolding(etf, 100, 100),), D(0), 0)
    a = ledger.create_unit(replace(CONFIG, name="甲")).unit_id
    b = ledger.create_unit(replace(CONFIG, name="乙")).unit_id
    allocate(
        account,
        a,
        cash=5000,
        lots=(AllocateLot(security=etf, shares=100, amount=D(100), fee=D(5), bought=date(2026, 11, 20)),),
    )
    allocate(account, b, cash=5000)
    store = PortfolioStore()
    a_buy1 = replace(plan(a, "buy", shares=100, fee="5", stock=etf), plan_id="p-a1", limit_price=D("1.200"))
    a_buy2 = replace(plan(a, "buy", shares=100, fee="5", stock=etf), plan_id="p-a2", limit_price=D("1.300"))
    b_buy = replace(plan(b, "buy", shares=200, fee="5", stock=etf), plan_id="p-b1", limit_price=D("1.250"))
    b_sell_reserved = replace(plan(b, "sell", shares=100, fee="5", stock=etf), plan_id="p-bs", limit_price=D("1.300"))
    ext_buy = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "ext-etf-buy"),
        NOW.date(),
        "fb-ext",
        etf,
        "buy",
        100,
        D(120),
        NOW,
    )
    ext_sell = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "ext-etf-sell"),
        NOW.date(),
        "fs-ext",
        etf,
        "sell",
        350,
        D(455),
        NOW,
    )
    with db.write() as tx:
        ledger.reserve(tx, "o-a1", a_buy1, account.account_resources(tx))
        ledger.apply_fill(tx, a_buy1, Fill("fa1", "o-a1", "ea1", NOW.date(), 100, D(120)), 0, D(0))
        ledger.reserve(tx, "o-a2", a_buy2, account.account_resources(tx))
        ledger.apply_fill(tx, a_buy2, Fill("fa2", "o-a2", "ea2", NOW.date(), 100, D(130)), 0, D(0))
        ledger.reserve(tx, "o-b1", b_buy, account.account_resources(tx))
        ledger.apply_fill(tx, b_buy, Fill("fb1", "o-b1", "eb1", NOW.date(), 200, D(250)), 0, D(0))
        store.create_reservation(
            tx,
            Reservation("r-bs", "o-bs", PositionKey(b, etf), D(0), 100, "active"),
            b_sell_reserved,
        )
        ledger.apply_external_fill(tx, ext_buy)
        allocations = {item.unit_id: item.shares for item in ledger.apply_external_fill(tx, ext_sell)}
        assert allocations == {"": 100, a: 200, b: 50}
        a_lots = [item for item in ledger.lots(tx, (a,)) if item.position.security == etf]
        assert len(a_lots) == 1
        assert a_lots[0].fill_id == "fa2"
        assert a_lots[0].remaining_shares == 100
        b_lots = [item for item in ledger.lots(tx, (b,)) if item.position.security == etf]
        assert len(b_lots) == 1
        assert b_lots[0].remaining_shares == 150


def test_manual_ordinary_stock_same_day_sell_stays_rejected(desk: LedgerDesk) -> None:
    ledger, _account, db, _facts = desk
    ledger.set_fee_rule(RULE)
    snapshot = AccountSnapshot("s-stk", NOW, D(10000), (), D(0), 0)
    buy_today = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "stk-buy"),
        NOW.date(),
        "f-stk-buy",
        STOCK,
        "buy",
        200,
        D(2000),
        NOW,
    )
    sell_today = ExternalFill(
        ExternalOrderRef("test", NOW.date(), "stk-sell"),
        NOW.date(),
        "f-stk-sell",
        STOCK,
        "sell",
        100,
        D(1000),
        NOW,
    )
    with db.write() as tx:
        ledger.establish_external_baseline(tx, snapshot)
        ledger.apply_external_fill(tx, buy_today)
    with pytest.raises(Rejected, match="不可卖"), db.write() as tx:
        ledger.apply_external_fill(tx, sell_today)
    with db.read() as tx:
        remaining = PortfolioStore().list_external_lots_for_consumption(tx, STOCK, NOW.date(), mature=False)
        assert [item.shares for item in remaining] == [200]
