"""
人工成交按公共账本接口归属、守恒与去重。
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest

from app.plugin_api.terminal import Exchange, ExternalOrderReference, FillEvidence, Security, Side
from contracts.common import Rejected
from contracts.ledger import AccountHolding
from storage.portfolio import PortfolioStore
from tests.test_ledger import (
    CONFIG,
    NOW,
    RULE,
    STOCK,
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
    fill = FillEvidence(
        ExternalOrderReference("test", NOW.date(), "manual"),
        NOW.date(),
        "f1",
        Security(Exchange.SH, STOCK.code),
        Side.SELL,
        100,
        D(1000),
        None,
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
    fill = FillEvidence(
        ExternalOrderReference("test", NOW.date(), "m"),
        NOW.date(),
        "f",
        Security(Exchange.SH, STOCK.code),
        Side.BUY,
        300,
        D(3000),
        None,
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
    fill = FillEvidence(
        ExternalOrderReference("test", date(2026, 11, 20), "m"),
        date(2026, 11, 20),
        "f",
        Security(Exchange.SH, STOCK.code),
        Side.SELL,
        100,
        D(1000),
        None,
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
    before = FillEvidence(
        ExternalOrderReference("test", NOW.date(), "same"),
        NOW.date(),
        "before",
        Security(Exchange.SH, STOCK.code),
        Side.BUY,
        100,
        D(1000),
        None,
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
    fill = FillEvidence(
        ExternalOrderReference("test", NOW.date(), "frozen"),
        NOW.date(),
        "frozen-fill",
        Security(Exchange.SH, STOCK.code),
        Side.SELL,
        100,
        D(1000),
        None,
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
    buy_a = FillEvidence(
        ExternalOrderReference("test", NOW.date(), "m-buy"),
        NOW.date(),
        "f1",
        Security(Exchange.SH, STOCK.code),
        Side.BUY,
        100,
        D(1000),
        None,
        NOW,
    )
    buy_b = replace(buy_a, fill_id="f2", quantity=200, amount=D(2000))
    sell = FillEvidence(
        ExternalOrderReference("test", NOW.date(), "m-sell"),
        NOW.date(),
        "f3",
        Security(Exchange.SH, STOCK.code),
        Side.SELL,
        100,
        D(1000),
        None,
        NOW,
    )
    with db.read() as tx:
        delta = ledger.manual_fills_cash_delta(tx, (buy_a, buy_b, sell))
        assert delta == -(D(3000) + D(6)) + (D(1000) - D(6))
        portfolio_store = PortfolioStore()
        assert portfolio_store.get_external_order_fee_state(tx, buy_a.reference) is None
        assert portfolio_store.get_external_order_fee_state(tx, sell.reference) is None
