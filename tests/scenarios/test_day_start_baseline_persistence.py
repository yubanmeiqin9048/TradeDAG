from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import cast

from tradedag_sdk import Security
from tradedag_sdk.types import PositionKey

from tradedag.market.models import MarketData
from tradedag.platform.db import SCHEMA_VERSION, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import AccountService, WorkbenchLedger
from tradedag.trading.models import AccountHolding, AccountSnapshot, AllocateLot, Allocation, FeeRule, Fill, UnitConfig

from ._helpers import (
    Evidence,
    confirm_allocation_fixture,
    make_plan,
    reconcile_fixture,
    wire_fixture_reconciliation,
)

BJ = timezone(timedelta(hours=8))
DAY1 = date(2026, 11, 20)
DAY2 = date(2026, 11, 23)
STOCK = Security("SH", "600000", "浦发银行")
RULE = FeeRule(D("0.00025"), D(5), D("0.00001"), D("0.0005"), D("0.00025"), D(5))


class _FixedTimeEvidence(Evidence):
    def __init__(self, db: WorkbenchDatabase, now: datetime) -> None:
        super().__init__(db)
        self._now = now

    def now(self) -> datetime:
        return self._now


def _open_ledger(db: WorkbenchDatabase, now: datetime) -> tuple[WorkbenchLedger, AccountService, Evidence]:
    facts = _FixedTimeEvidence(db, now)
    ledger = WorkbenchLedger(db, cast(MarketData, facts), facts)
    account = AccountService(db, ledger, facts)
    wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))
    return ledger, account, facts


def test_day_start_baseline_persists_across_intraday_reopen_and_isolates_units_and_cycles(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 24
    root = tmp_path / "wb"
    db = replace(WorkbenchDatabase.initialize(root, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    now = datetime(2026, 11, 23, 10, 5, tzinfo=BJ)
    ledger, account, facts = _open_ledger(db, now)

    ledger.set_fee_rule(RULE)
    live_a = ledger.create_unit(UnitConfig("实盘甲", 5))
    live_b = ledger.create_unit(UnitConfig("实盘乙", 5))
    sim_a = ledger.create_unit(UnitConfig("模拟甲", 5), environment="simulated", initial_cash=D(100000))
    ledger.set_unit_fee(sim_a.unit_id, RULE)

    facts.snapshot = AccountSnapshot("s1", now, D(100000), (AccountHolding(STOCK, 1500, 1500),), D(0), 0)
    reconcile_fixture(account)
    alloc_a = account.preview_allocation(
        Allocation(
            account_snapshot_id=facts.snapshot.account_snapshot_id,
            unit_id=live_a.unit_id,
            cash=D(50000),
            lots=(AllocateLot(security=STOCK, bought=DAY1, shares=1000, amount=D(10000), fee=D(5)),),
        )
    )
    confirm_allocation_fixture(account, alloc_a.allocation_id)
    alloc_b = account.preview_allocation(
        Allocation(
            account_snapshot_id=facts.snapshot.account_snapshot_id,
            unit_id=live_b.unit_id,
            cash=D(50000),
            lots=(AllocateLot(security=STOCK, bought=DAY1, shares=500, amount=D(5000), fee=D(5)),),
        )
    )
    confirm_allocation_fixture(account, alloc_b.allocation_id)

    with db.read() as tx:
        before = ledger.day_start_positions(tx, (live_a.unit_id, live_b.unit_id, sim_a.unit_id), as_of=DAY2)
    assert before[PositionKey(live_a.unit_id, STOCK)] == 1000
    assert before[PositionKey(live_b.unit_id, STOCK)] == 500
    assert before.get(PositionKey(sim_a.unit_id, STOCK), 0) == 0

    sell_plan = replace(
        make_plan(live_a.unit_id, "sell", shares=300), plan_id="plan-live-sell", limit_price=D("10.50"), fee_rule=RULE
    )
    with db.write() as tx:
        ledger.reserve(tx, "ord-live-sell", sell_plan, account.account_resources(tx))
        ledger.apply_fill(
            tx,
            sell_plan,
            Fill("fill-1", "ord-live-sell", "ext-1", DAY2, 100, D(1050)),
            0,
            D(0),
        )
        ledger.apply_fill(
            tx,
            sell_plan,
            Fill("fill-2", "ord-live-sell", "ext-1", DAY2, 200, D(2100)),
            100,
            D(1050),
        )

    sim_buy_plan = replace(
        make_plan(sim_a.unit_id, "buy", shares=400),
        plan_id="plan-sim-buy",
        limit_price=D("10.00"),
        fee_rule=RULE,
        environment="simulated",
        cycle_id=sim_a.cycle_id,
    )
    with db.write() as tx:
        ledger.reserve(tx, "ord-sim-buy", sim_buy_plan, None)
        ledger.apply_fill(
            tx,
            sim_buy_plan,
            Fill("fill-sim-1", "ord-sim-buy", "", DAY2, 400, D(4000)),
            0,
            D(0),
        )

    reopened_db = replace(WorkbenchDatabase.open(root, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    reopened_ledger, _, _ = _open_ledger(reopened_db, datetime(2026, 11, 23, 13, 5, tzinfo=BJ))

    with reopened_db.read() as tx:
        after_reopen = reopened_ledger.day_start_positions(
            tx, (live_a.unit_id, live_b.unit_id, sim_a.unit_id), as_of=DAY2
        )
        positions = {p.position: p.shares for p in reopened_ledger.positions(tx, (live_a.unit_id, sim_a.unit_id))}

    assert positions[PositionKey(live_a.unit_id, STOCK)] == 700
    assert positions[PositionKey(sim_a.unit_id, STOCK)] == 400
    assert after_reopen[PositionKey(live_a.unit_id, STOCK)] == 1000
    assert after_reopen[PositionKey(live_b.unit_id, STOCK)] == 500
    assert after_reopen[PositionKey(sim_a.unit_id, STOCK)] == 0

    next_day = date(2026, 11, 24)
    with reopened_db.read() as tx:
        next_day_baseline = reopened_ledger.day_start_positions(
            tx, (live_a.unit_id, live_b.unit_id, sim_a.unit_id), as_of=next_day
        )
    assert next_day_baseline[PositionKey(live_a.unit_id, STOCK)] == 700
    assert next_day_baseline[PositionKey(live_b.unit_id, STOCK)] == 500
    assert next_day_baseline[PositionKey(sim_a.unit_id, STOCK)] == 400

    assert sim_a.cycle_id is not None
    reopened_ledger.reset_simulation(sim_a.unit_id, sim_a.cycle_id, D(100000))
    with reopened_db.read() as tx:
        after_reset = reopened_ledger.day_start_positions(tx, (sim_a.unit_id,), as_of=DAY2)
    assert after_reset.get(PositionKey(sim_a.unit_id, STOCK), 0) == 0
