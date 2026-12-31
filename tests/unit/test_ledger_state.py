from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from tradedag_sdk import BEIJING, CorporateAction, Rejected, Security

from tests.support.scenes import Clock
from tradedag.formula.models import ConstantValue
from tradedag.kernel.types import PositionKey
from tradedag.trading.ledger.state import LedgerState
from tradedag.trading.models import FeeRule, Fill, Lot, Plan, UnitConfig
from tradedag.workflow.models import Pricing, TradeRule

STOCK = Security("SZ", "000001", "平安银行")
ETF = Security("SH", "510300", "沪深300ETF")
D1 = date(2026, 11, 20)
D2 = date(2026, 11, 23)
ZERO_FEE = FeeRule(Decimal(0), Decimal(0), Decimal(0), Decimal(0), Decimal(0), Decimal(0))
STD_FEE = FeeRule(
    Decimal("0.001"),
    Decimal(5),
    Decimal(0),
    Decimal("0.001"),
    Decimal("0.00025"),
    Decimal(5),
)


def _plan(
    unit_id: str,
    security: Security,
    side: str,
    shares: int,
    price: Decimal,
    fee_rule: FeeRule,
    cycle_id: str | None,
    *,
    environment: str = "simulated",
    at: datetime,
) -> Plan:
    amount = price * shares
    fee = LedgerState.cumulative_fee(fee_rule, "buy" if side == "buy" else "sell", amount, security)
    return Plan(
        plan_id=uuid4().hex,
        batch_id=uuid4().hex,
        intent_ids=(uuid4().hex,),
        main_node_id="trade-1",
        position=PositionKey(unit_id, security),
        side="buy" if side == "buy" else "sell",
        limit_price=price,
        shares=shares,
        estimated_fee=fee,
        fee_rule=fee_rule,
        rule=TradeRule(1, Pricing("value", value=ConstantValue(float(price), "yuan"))),
        input_ids=(),
        generated_at=at,
        deadline=at + timedelta(minutes=10),
        status="submitted",
        reason=None,
        cycle_id=cycle_id,
        environment="live" if environment == "live" else "simulated",
    )


def test_ledger_state_pure_memory_buy_sell_fifo_and_reservations() -> None:
    clock = Clock(datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING))
    ledger = LedgerState(clock, account_fee_rule=STD_FEE, held_days_fn=lambda bought, as_of: (as_of - bought).days)
    unit = ledger.add_unit(UnitConfig("模拟甲", 2), initial_cash=Decimal(50000), fee_rule=STD_FEE)

    buy_plan = _plan(unit.unit_id, STOCK, "buy", 1000, Decimal("10.00"), STD_FEE, unit.cycle_id, at=clock.now())
    res = ledger.reserve("ord-buy-1", buy_plan, as_of=D1)
    assert res.status == "active"
    assert res.cash == Decimal("10010.00")
    assert ledger.get_unit(unit.unit_id).reserved_cash == Decimal("10010.00")
    assert ledger.get_unit(unit.unit_id).occupied_holding_quota == 1

    settlement_buy = ledger.apply_fill(
        buy_plan,
        Fill("fill-1", "ord-buy-1", "ext-1", D1, 1000, Decimal("10000.00")),
        0,
        Decimal(0),
    )
    assert settlement_buy.fee == Decimal("10.00")
    assert settlement_buy.unit_cash == Decimal("39990.00")
    assert settlement_buy.reservation_status == "consumed"

    pos_d1 = ledger.positions((unit.unit_id,), as_of=D1)
    assert len(pos_d1) == 1
    assert pos_d1[0].shares == 1000
    assert pos_d1[0].sellable_shares == 0

    pos_d2 = ledger.positions((unit.unit_id,), as_of=D2)
    assert pos_d2[0].sellable_shares == 1000

    ledger.freeze_day_start_positions(D2)
    assert ledger.day_start_positions((unit.unit_id,), as_of=D2) == {PositionKey(unit.unit_id, STOCK): 1000}

    clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    sell_plan = _plan(unit.unit_id, STOCK, "sell", 400, Decimal("12.00"), STD_FEE, unit.cycle_id, at=clock.now())
    sell_res = ledger.reserve("ord-sell-1", sell_plan, as_of=D2)
    assert sell_res.shares == 400
    assert ledger.positions((unit.unit_id,), as_of=D2)[0].sellable_shares == 600

    settlement_sell = ledger.apply_fill(
        sell_plan,
        Fill("fill-2", "ord-sell-1", "ext-2", D2, 400, Decimal("4800.00")),
        0,
        Decimal(0),
    )
    assert settlement_sell.fee == Decimal("9.80")
    assert settlement_sell.cost_removed == Decimal("4004.00")
    assert ledger.positions((unit.unit_id,), as_of=D2)[0].shares == 600


def test_ledger_state_etf_same_day_sellable_and_release_remainder() -> None:
    clock = Clock(datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING))
    ledger = LedgerState(clock, account_fee_rule=ZERO_FEE)
    unit = ledger.add_unit(UnitConfig("T+0单元", 3), initial_cash=Decimal(10000), fee_rule=ZERO_FEE)

    buy_plan = _plan(unit.unit_id, ETF, "buy", 500, Decimal("4.00"), ZERO_FEE, unit.cycle_id, at=clock.now())
    ledger.reserve("ord-etf-buy", buy_plan, as_of=D1)
    ledger.apply_fill(
        buy_plan,
        Fill("fill-etf-1", "ord-etf-buy", "", D1, 500, Decimal("2000.00")),
        0,
        Decimal(0),
        buy_same_day_sellable=True,
    )
    pos = ledger.positions((unit.unit_id,), as_of=D1)[0]
    assert pos.shares == 500
    assert pos.sellable_shares == 500

    sell_plan = _plan(unit.unit_id, ETF, "sell", 300, Decimal("4.10"), ZERO_FEE, unit.cycle_id, at=clock.now())
    ledger.reserve("ord-etf-sell", sell_plan, as_of=D1)
    assert ledger.positions((unit.unit_id,), as_of=D1)[0].sellable_shares == 200
    ledger.release_remainder("ord-etf-sell")
    ledger.release_remainder("ord-etf-sell")
    assert ledger.positions((unit.unit_id,), as_of=D1)[0].sellable_shares == 500


def test_ledger_state_corporate_actions_cash_dividend_and_bonus_shares() -> None:
    clock = Clock(datetime(2026, 11, 23, 9, 0, tzinfo=BEIJING))
    ledger = LedgerState(clock, account_fee_rule=ZERO_FEE)
    unit = ledger.add_unit(UnitConfig("分红单元", 2), initial_cash=Decimal("1000.00"), fee_rule=ZERO_FEE)
    ledger.add_lot(
        Lot(
            lot_id="lot-1",
            position=PositionKey(unit.unit_id, STOCK),
            trading_date=D1,
            remaining_shares=1000,
            remaining_amount=Decimal("10000.00"),
            remaining_fee=Decimal("0.00"),
            fill_id="f-seed",
        )
    )
    action = CorporateAction(
        ex_date=D2,
        cash_dividend_per_10=Decimal("2.50"),
        bonus_shares_per_10=Decimal("3.0"),
        rights_shares_per_10=Decimal(0),
        rights_price=Decimal(0),
    )
    records = ledger.apply_corporate_actions(D2, {(STOCK.market, STOCK.code): (action,)})
    assert len(records) == 1
    assert records[0].cash_payout == Decimal("250.00")
    assert records[0].added_shares == 300
    assert ledger.get_unit(unit.unit_id).cash == Decimal("1250.00")
    pos = ledger.positions((unit.unit_id,), as_of=D2)[0]
    assert pos.shares == 1300


def test_ledger_state_config_and_cycle_validation() -> None:
    clock = Clock(datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING))
    ledger = LedgerState(clock)
    with pytest.raises(Rejected) as missing_fee:
        ledger.fee_rule()
    assert missing_fee.value.problem.code == "missing_input"

    with pytest.raises(Rejected):
        ledger.add_unit(UnitConfig("", 2))
    with pytest.raises(Rejected):
        ledger.add_unit(UnitConfig("超仓", 2, max_single_position_pct=Decimal("1.5")))

    unit = ledger.add_unit(UnitConfig("重置单元", 2), initial_cash=Decimal(20000))
    ledger.adjust_cash(unit.unit_id, Decimal(5000))
    assert ledger.get_unit(unit.unit_id).cash == Decimal(25000)
    reset_unit = ledger.reset_simulation_cycle(unit.unit_id, initial_cash=Decimal(10000))
    assert reset_unit.cash == Decimal(10000)
    assert len(ledger.cycles(unit.unit_id)) == 2
