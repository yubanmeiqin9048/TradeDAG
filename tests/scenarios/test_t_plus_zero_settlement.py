from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from tradedag_sdk import BEIJING, BookLevel, Rejected, Security
from tradedag_sdk.types import PositionKey

from tests.support.memory_uow import MemoryUnitOfWork
from tests.support.terminal_fake import fill_fact, order_fact
from tradedag.formula.models import ConstantValue
from tradedag.market.models import MarketData
from tradedag.market.service import MarketService
from tradedag.platform.db import WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import AccountService, WorkbenchLedger
from tradedag.trading.models import AccountHolding, AccountSnapshot, FeeRule, Fill, Lot, Plan, Reservation
from tradedag.workflow.models import Pricing, TradeRule

from ._helpers import (
    LEDGER_CONFIG as CONFIG,
)
from ._helpers import (
    LEDGER_NOW as NOW,
)
from ._helpers import (
    Evidence,
    MatchingScene,
    buy_node,
    securities_node,
    sell_node,
    wire_fixture_reconciliation,
)
from ._helpers import (
    create_sim_unit as _create_sim_unit,
)
from ._helpers import (
    save_graph as _save_graph,
)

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


T0_ETF = Security("SH", "518880")
T1_ETF = Security("SH", "510300")
UNKNOWN_ETF = Security("SZ", "159915")
ORDINARY_STOCK = Security("SZ", "000001")

ETF_FEE_RULE = {
    "commission_rate": "0.00025",
    "minimum_commission": "5",
    "transfer_fee_rate": "0.00001",
    "stamp_tax_rate": "0.0005",
    "etf_commission_rate": "0.00025",
    "etf_minimum_commission": "5",
}


def _configure_etf_book(
    scene: MatchingScene,
    security: Security,
    price: str,
    *,
    shares: int = 5000,
    source_time: datetime | None = None,
    lower: str = "1.000",
    upper: str = "20.000",
) -> None:
    p = Decimal(price)
    scene.last_price[security] = p
    scene.lower_limit[security] = Decimal(lower)
    scene.upper_limit[security] = Decimal(upper)
    scene.bids[security] = (BookLevel(1, p, Decimal(shares)),)
    scene.asks[security] = (BookLevel(1, p, Decimal(shares)),)
    scene.sequence[security] = (scene.sequence.get(security) or 0) + 1
    scene.source_time[security] = source_time or scene.clock.now()


def test_same_day_sellable_persisted_on_plan_and_lot_and_survives_reopen(tmp_path: Path) -> None:
    db_dir = tmp_path / "t0_persist"
    scene = MatchingScene(db_dir)
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.market_capability.t_plus_zero[T0_ETF] = True
    scene.market_capability.t_plus_zero[T1_ETF] = False
    scene.market_capability.t_plus_zero[UNKNOWN_ETF] = None
    scene.market_capability.t_plus_zero[ORDINARY_STOCK] = True

    _configure_etf_book(scene, T0_ETF, "5.000")
    _configure_etf_book(scene, T1_ETF, "4.000")
    _configure_etf_book(scene, UNKNOWN_ETF, "2.500")
    _configure_etf_book(scene, ORDINARY_STOCK, "10.00", lower="9.00", upper="11.00")

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "T0持久化单元", initial_cash="100000", max_holdings=4, fee_rule=ETF_FEE_RULE)
        uid = unit["unit_id"]

        for sec, price in (
            (T0_ETF, "5.000"),
            (T1_ETF, "4.000"),
            (UNKNOWN_ETF, "2.500"),
            (ORDINARY_STOCK, "10.00"),
        ):
            wf = s.call("POST", "workflows", {"name": f"买入{sec.code}"})
            wid, rev = wf["workflow_id"], wf["revision_id"]
            saved = _save_graph(
                s,
                wid,
                rev,
                {
                    "secs": securities_node(sec),
                    "buy": buy_node([uid], confirmation="manual", price=price, shares=1000),
                },
                [("secs", "buy")],
                {"entry": ["secs"]},
            )
            rev = saved["revision_id"]
            s.call("POST", f"workflows/{wid}/resume")
            s.call("POST", f"workflows/{wid}/entries/entry/resume")
            s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

            rid = s.run(wid, rev)
            (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
            (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
            expected_t0 = sec == T0_ETF
            assert plan["same_day_sellable"] is expected_t0

            order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
            s.sequence[sec] = (s.sequence.get(sec) or 0) + 1
            s.source_time[sec] = s.clock.now() + timedelta(seconds=1)
            s.tick_market(sec)
            done = s.call("GET", f"orders/{order['order_id']}")
            assert done["termination"] == "filled" and done["filled_shares"] == 1000

        lots = {
            (lot["position"]["security"]["market"], lot["position"]["security"]["code"]): lot
            for lot in s.call("GET", f"lots?unit_id={uid}")["items"]
        }
        assert lots[("SH", "518880")]["same_day_sellable"] is True
        assert lots[("SH", "510300")]["same_day_sellable"] is False
        assert lots[("SZ", "159915")]["same_day_sellable"] is False
        assert lots[("SZ", "000001")]["same_day_sellable"] is False

        positions = {
            (pos["position"]["security"]["market"], pos["position"]["security"]["code"]): pos
            for pos in s.call("GET", f"positions?unit_id={uid}")["items"]
        }
        assert positions[("SH", "518880")]["sellable_shares"] == 1000
        assert positions[("SH", "510300")]["sellable_shares"] == 0
        assert positions[("SZ", "159915")]["sellable_shares"] == 0
        assert positions[("SZ", "000001")]["sellable_shares"] == 0

        overview = s.call("GET", f"overview/positions?environment=simulated&unit_id={uid}")
        ov_positions = {(row["security"]["market"], row["security"]["code"]): row for row in overview["items"]}
        assert ov_positions[("SH", "518880")]["sellable_shares"] == 1000
        assert ov_positions[("SH", "510300")]["sellable_shares"] == 0
        assert ov_positions[("SZ", "159915")]["sellable_shares"] == 0
        assert ov_positions[("SZ", "000001")]["sellable_shares"] == 0

    scene.market_capability.t_plus_zero.clear()
    scene.clock.at = datetime(2026, 11, 23, 13, 30, tzinfo=BEIJING)
    with scene.open_sim(plugin_available=False) as s2:
        calls_before = len(s2.market_capability.calls)
        quote_calls_before = s2.quote_calls

        lots_after = {
            (lot["position"]["security"]["market"], lot["position"]["security"]["code"]): lot
            for lot in s2.call("GET", f"lots?unit_id={uid}")["items"]
        }
        assert lots_after[("SH", "518880")]["same_day_sellable"] is True
        assert lots_after[("SH", "510300")]["same_day_sellable"] is False
        assert lots_after[("SZ", "159915")]["same_day_sellable"] is False
        assert lots_after[("SZ", "000001")]["same_day_sellable"] is False

        positions_after = {
            (pos["position"]["security"]["market"], pos["position"]["security"]["code"]): pos
            for pos in s2.call("GET", f"positions?unit_id={uid}")["items"]
        }
        assert positions_after[("SH", "518880")]["sellable_shares"] == 1000
        assert positions_after[("SH", "510300")]["sellable_shares"] == 0
        assert positions_after[("SZ", "159915")]["sellable_shares"] == 0
        assert positions_after[("SZ", "000001")]["sellable_shares"] == 0
        assert len(s2.market_capability.calls) == calls_before
        assert s2.quote_calls == quote_calls_before


def _run_and_fill_sim_order(
    scene: MatchingScene,
    uid: str,
    security: Security,
    *,
    action: str,
    price: str,
    shares: int | None = None,
    name: str,
) -> dict[str, Any]:
    wf = scene.call("POST", "workflows", {"name": name})
    wid, rev = wf["workflow_id"], wf["revision_id"]
    if action == "buy":
        assert shares is not None
        trade = buy_node([uid], confirmation="manual", price=price, shares=shares)
    else:
        trade = sell_node(confirmation="manual", price=price)
        trade["unit_scope"] = "fixed"
        trade["unit_ids"] = [uid]
        if shares is not None:
            trade["sizing"] = {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}}
    saved = _save_graph(
        scene,
        wid,
        rev,
        {"secs": securities_node(security), "trade": trade},
        [("secs", "trade")],
        {"entry": ["secs"]},
    )
    rev = saved["revision_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    scene.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})
    rid = scene.run(wid, rev)
    (batch,) = scene.call("GET", f"batches?run_id={rid}")["items"]
    (plan,) = scene.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
    order = scene.call("POST", f"plans/{plan['plan_id']}/confirm")
    scene.sequence[security] = (scene.sequence.get(security) or 0) + 1
    scene.source_time[security] = scene.clock.now() + timedelta(seconds=1)
    scene.tick_market(security)
    done = scene.call("GET", f"orders/{order['order_id']}")
    assert done["termination"] == "filled", done
    return done


def test_simulated_t0_fifo_sell_consumes_historical_before_same_day_and_replays_overview(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "t0_fifo")
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.market_capability.t_plus_zero[T0_ETF] = True
    _configure_etf_book(scene, T0_ETF, "4.000")

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "T0全仓FIFO", initial_cash="100000", max_holdings=2, fee_rule=ETF_FEE_RULE)
        uid = unit["unit_id"]

        _run_and_fill_sim_order(s, uid, T0_ETF, action="buy", price="4.000", shares=300, name="D1买300")

        next_day = datetime(2026, 11, 24, 10, 0, tzinfo=BEIJING)
        _configure_etf_book(s, T0_ETF, "5.000", source_time=next_day)
        s.advance(next_day)
        _run_and_fill_sim_order(s, uid, T0_ETF, action="buy", price="5.000", shares=500, name="D2买500")

        _configure_etf_book(s, T0_ETF, "5.200")
        _run_and_fill_sim_order(s, uid, T0_ETF, action="buy", price="5.200", shares=400, name="D2买400")

        (pos_before_sell,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos_before_sell["shares"] == 1200 and pos_before_sell["sellable_shares"] == 1200

        _configure_etf_book(s, T0_ETF, "5.500")
        _run_and_fill_sim_order(s, uid, T0_ETF, action="sell", price="5.500", shares=600, name="D2卖600")

        lots = s.call("GET", f"lots?unit_id={uid}")["items"]
        assert sorted(
            (
                lot["trading_date"],
                lot["remaining_shares"],
                Decimal(lot["remaining_amount"]),
                Decimal(lot["remaining_fee"]),
                lot["same_day_sellable"],
            )
            for lot in lots
        ) == [
            ("2026-11-24", 200, Decimal("1000.00"), Decimal("2.00"), True),
            ("2026-11-24", 400, Decimal("2080.00"), Decimal("5.00"), True),
        ]

        (ov_pos,) = s.call("GET", f"overview/positions?environment=simulated&unit_id={uid}")["items"]
        assert ov_pos["shares"] == 600
        assert ov_pos["sellable_shares"] == 600
        assert ov_pos["holding_days"] == 0
        assert ov_pos["holding_trading_days"] == 0

        (closed_1,) = s.call("GET", f"overview/closed-trades?environment=simulated&unit_id={uid}")["items"]
        assert closed_1["shares"] == 600
        assert closed_1["buy_date"] == "2026-11-23"
        assert closed_1["holding_trading_days"] == 1
        assert Decimal(closed_1["realized_pnl"]) == Decimal("587.00")

        _configure_etf_book(s, T0_ETF, "5.600")
        _run_and_fill_sim_order(s, uid, T0_ETF, action="sell", price="5.600", shares=600, name="D2清仓600")

        assert s.call("GET", f"lots?unit_id={uid}")["items"] == []
        closed_all = s.call("GET", f"overview/closed-trades?environment=simulated&unit_id={uid}")["items"]
        assert len(closed_all) == 2
        by_proceeds = {Decimal(row["proceeds"]): row for row in closed_all}
        closed_2 = by_proceeds[Decimal("3355.00")]
        assert closed_2["buy_date"] == "2026-11-24"
        assert closed_2["holding_days"] == 0
        assert closed_2["holding_trading_days"] == 0
        assert Decimal(closed_2["realized_pnl"]) == Decimal("268.00")

        buys = s.call("GET", f"overview/buys?environment=simulated&unit_id={uid}")["items"]
        assert len(buys) == 3
        assert all(row["sold_shares"] == row["bought_shares"] for row in buys)
        assert sum((Decimal(row["realized_pnl"]) for row in buys), Decimal(0)) == Decimal("855.00")


def test_simulated_forbids_selling_same_day_lots_without_same_day_sellable(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "t1_guard")
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.market_capability.t_plus_zero[T1_ETF] = False
    scene.market_capability.t_plus_zero[UNKNOWN_ETF] = None
    _configure_etf_book(scene, T1_ETF, "4.000")
    _configure_etf_book(scene, UNKNOWN_ETF, "2.500")

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "T1保护单元", initial_cash="100000", max_holdings=3, fee_rule=ETF_FEE_RULE)
        uid = unit["unit_id"]
        cycle_id = unit["cycle_id"]

        _run_and_fill_sim_order(s, uid, T1_ETF, action="buy", price="4.000", shares=1000, name="买T1")
        _run_and_fill_sim_order(s, uid, UNKNOWN_ETF, action="buy", price="2.500", shares=1000, name="买未知")

        for sec, price in ((T1_ETF, "4.000"), (UNKNOWN_ETF, "2.500")):
            wf = s.call("POST", "workflows", {"name": f"当日卖{sec.code}"})
            wid, rev = wf["workflow_id"], wf["revision_id"]
            trade = sell_node(confirmation="manual", price=price)
            trade["unit_scope"] = "fixed"
            trade["unit_ids"] = [uid]
            saved = _save_graph(
                s,
                wid,
                rev,
                {"secs": securities_node(sec), "sell": trade},
                [("secs", "sell")],
                {"entry": ["secs"]},
            )
            rev = saved["revision_id"]
            s.call("POST", f"workflows/{wid}/resume")
            s.call("POST", f"workflows/{wid}/entries/entry/resume")
            s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})
            rid = s.run(wid, rev)
            (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
            assert s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"] == []

        ledger = cast(WorkbenchLedger, cast(Any, s.http.app).state.ledger)
        sell_plan = Plan(
            plan_id="forced-sell-plan",
            batch_id="forced-batch",
            intent_ids=("forced-intent",),
            main_node_id="sell",
            position=PositionKey(uid, T1_ETF),
            side="sell",
            limit_price=Decimal("4.000"),
            shares=1000,
            estimated_fee=Decimal("5.00"),
            fee_rule=FeeRule(
                Decimal("0.00025"),
                Decimal(5),
                Decimal("0.00001"),
                Decimal("0.0005"),
                Decimal("0.00025"),
                Decimal(5),
            ),
            rule=TradeRule(1, Pricing("value", value=ConstantValue(4.0, "yuan")), "manual"),
            input_ids=(),
            generated_at=s.clock.now(),
            deadline=s.clock.now() + timedelta(minutes=5),
            status="submitted",
            reason=None,
            cycle_id=cycle_id,
            environment="simulated",
        )
        with pytest.raises(Rejected) as exc_info, ledger.uow.write() as tx:
            ledger.store.create_reservation(
                tx,
                Reservation("forced-res", "forced-order", PositionKey(uid, T1_ETF), Decimal(0), 1000, "active"),
                sell_plan,
            )
            ledger.apply_fill(
                tx,
                sell_plan,
                Fill("forced-fill", "forced-order", "", date(2026, 11, 23), 1000, Decimal("4000.00")),
                0,
                Decimal(0),
            )
        assert exc_info.value.problem.code == "insufficient_evidence"


def _create_live_plan(
    scene: MatchingScene,
    uid: str,
    security: Security,
    *,
    action: str,
    price: str,
    shares: int,
    name: str,
) -> dict[str, Any]:
    wf = scene.call("POST", "workflows", {"name": name})
    wid, rev = wf["workflow_id"], wf["revision_id"]
    if action == "buy":
        trade = buy_node([uid], confirmation="manual", price=price, shares=shares)
    else:
        trade = sell_node(confirmation="manual", price=price)
        trade["unit_scope"] = "fixed"
        trade["unit_ids"] = [uid]
        trade["sizing"] = {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}}
    saved = _save_graph(
        scene,
        wid,
        rev,
        {"secs": securities_node(security), "trade": trade},
        [("secs", "trade")],
        {"entry": ["secs"]},
    )
    rev = saved["revision_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    scene.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
    rid = scene.run(wid, rev, advance_clock=False)
    (batch,) = scene.call("GET", f"batches?run_id={rid}")["items"]
    (plan,) = scene.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
    return plan


def test_live_t0_etf_roundtrip_and_pure_db_account_resources_projection_across_reopen(tmp_path: Path) -> None:
    db_dir = tmp_path / "live_t0"
    scene = MatchingScene(db_dir)
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.window.available_cash = Decimal(100000)
    scene.window.holdings = ()
    scene.market_capability.t_plus_zero[T0_ETF] = True
    scene.market_capability.t_plus_zero[T1_ETF] = False
    scene.market_capability.t_plus_zero[UNKNOWN_ETF] = None
    _configure_etf_book(scene, T0_ETF, "5.000")
    _configure_etf_book(scene, T1_ETF, "4.000")
    _configure_etf_book(scene, UNKNOWN_ETF, "2.500")

    with scene.open(plugin_available=True) as s:
        uid = s.setup_unit("实盘T0单元", 50000)
        s.call("PUT", f"units/{uid}", {"name": "实盘T0单元", "max_holdings": 4})

        for idx, (sec, price, amount) in enumerate(
            ((T0_ETF, "5.000", "5000.00"), (T1_ETF, "4.000", "4000.00"), (UNKNOWN_ETF, "2.500", "2500.00")),
            1,
        ):
            plan = _create_live_plan(s, uid, sec, action="buy", price=price, shares=1000, name=f"实盘买{sec.code}")
            assert plan["same_day_sellable"] is (sec == T0_ETF)
            order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
            contract = order["external_order_id"]
            assert contract is not None
            s.window.orders += (
                order_fact(
                    sec.code,
                    sec.market,
                    "买入",
                    contract,
                    "20261123",
                    quantity="1000",
                    filled="1000",
                    price=price,
                    status="已成",
                    cancelled="0",
                    amount=amount,
                ),
            )
            s.window.fills += (
                fill_fact(
                    sec.code,
                    sec.market,
                    "买入",
                    contract,
                    "20261123",
                    filled_day="20261123",
                    identity=f"fb{idx}",
                    quantity="1000",
                    amount=amount,
                ),
            )
            settled = s.call("POST", f"orders/{order['order_id']}/query")
            assert settled["reconciliation"] == "reconciled" and settled["filled_shares"] == 1000

        calls_before = len(s.market_capability.calls)
        quote_before = s.quote_calls
        resources = s.call("GET", "account/resources")
        projected = {(row["security"]["market"], row["security"]["code"]): row for row in resources["holdings"]}
        assert projected[("SH", "518880")]["shares"] == 1000
        assert projected[("SH", "518880")]["sellable_shares"] == 1000
        assert projected[("SH", "510300")]["shares"] == 1000
        assert projected[("SH", "510300")]["sellable_shares"] == 0
        assert projected[("SZ", "159915")]["shares"] == 1000
        assert projected[("SZ", "159915")]["sellable_shares"] == 0
        assert len(s.market_capability.calls) == calls_before
        assert s.quote_calls == quote_before

        _configure_etf_book(s, T0_ETF, "5.100")
        sell_plan = _create_live_plan(s, uid, T0_ETF, action="sell", price="5.100", shares=400, name="实盘T0卖400")
        plan_res = s.call("GET", f"plans/{sell_plan['plan_id']}/resources")
        assert plan_res["account_resource_issues"] == [], plan_res
        assert plan_res["unit_sellable_shares"] == 1000
        assert plan_res["account_sellable_shares"] == 1000

        sell_order = s.call("POST", f"plans/{sell_plan['plan_id']}/confirm")
        sell_contract = sell_order["external_order_id"]
        assert sell_contract is not None

        reserved_resources = s.call("GET", "account/resources")
        projected_reserved = {
            (row["security"]["market"], row["security"]["code"]): row for row in reserved_resources["holdings"]
        }
        assert projected_reserved[("SH", "518880")]["shares"] == 1000
        assert projected_reserved[("SH", "518880")]["sellable_shares"] == 600

        s.window.orders += (
            order_fact(
                T0_ETF.code,
                T0_ETF.market,
                "卖出",
                sell_contract,
                "20261123",
                quantity="400",
                filled="400",
                price="5.100",
                status="已成",
                cancelled="0",
                amount="2040.00",
            ),
        )
        s.window.fills += (
            fill_fact(
                T0_ETF.code,
                T0_ETF.market,
                "卖出",
                sell_contract,
                "20261123",
                filled_day="20261123",
                identity="fs1",
                quantity="400",
                amount="2040.00",
            ),
        )
        settled_sell = s.call("POST", f"orders/{sell_order['order_id']}/query")
        assert settled_sell["reconciliation"] == "reconciled" and settled_sell["filled_shares"] == 400

        pos_map = {
            (row["position"]["security"]["market"], row["position"]["security"]["code"]): row
            for row in s.call("GET", f"positions?unit_id={uid}")["items"]
        }
        assert pos_map[("SH", "518880")]["shares"] == 600
        assert pos_map[("SH", "518880")]["sellable_shares"] == 600

        final_resources = s.call("GET", "account/resources")
        projected_final = {
            (row["security"]["market"], row["security"]["code"]): row for row in final_resources["holdings"]
        }
        assert projected_final[("SH", "518880")]["shares"] == 600
        assert projected_final[("SH", "518880")]["sellable_shares"] == 600

        (closed,) = s.call("GET", f"overview/closed-trades?environment=live&unit_id={uid}")["items"]
        assert closed["holding_days"] == 0
        assert closed["holding_trading_days"] == 0
        assert Decimal(closed["realized_pnl"]) == Decimal("33.00")

    scene.market_capability.t_plus_zero.clear()
    calls_before = len(scene.market_capability.calls)
    quote_before = scene.quote_calls
    db = replace(WorkbenchDatabase.open(db_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    market = MarketService(scene.clock, scene.market_capability, source="memory")
    try:
        ledger = WorkbenchLedger(db, market, scene.clock)
        account = AccountService(db, ledger, scene.clock)
        with db.read() as tx:
            resources_after = account.account_resources(tx)
            lots_after = {lot.position.security: lot for lot in ledger.store.list_active_lots(tx, (uid,))}
        projected_after = {row.security: row for row in resources_after.holdings}
        assert projected_after[T0_ETF].shares == 600
        assert projected_after[T0_ETF].sellable_shares == 600
        assert projected_after[T1_ETF].shares == 1000
        assert projected_after[T1_ETF].sellable_shares == 0
        assert projected_after[UNKNOWN_ETF].shares == 1000
        assert projected_after[UNKNOWN_ETF].sellable_shares == 0
        assert len(scene.market_capability.calls) == calls_before
        assert scene.quote_calls == quote_before
        assert lots_after[T0_ETF].remaining_shares == 600
        assert lots_after[T0_ETF].same_day_sellable is True
        assert lots_after[T1_ETF].same_day_sellable is False
        assert lots_after[UNKNOWN_ETF].same_day_sellable is False
    finally:
        market.close()


def test_establish_external_baseline_counts_same_day_sellable_unit_etf_lots(desk: LedgerDesk) -> None:
    ledger, _, db, _ = desk
    uid = ledger.create_unit(CONFIG).unit_id
    plan = Plan(
        plan_id="baseline-buy-plan",
        batch_id="baseline-batch",
        intent_ids=("baseline-intent",),
        main_node_id="buy",
        position=PositionKey(uid, T0_ETF),
        side="buy",
        limit_price=Decimal("5.000"),
        shares=500,
        estimated_fee=Decimal("5.00"),
        fee_rule=FeeRule(
            Decimal("0.00025"),
            Decimal(5),
            Decimal("0.00001"),
            Decimal("0.0005"),
            Decimal("0.00025"),
            Decimal(5),
        ),
        rule=TradeRule(1, Pricing("value", value=ConstantValue(5.0, "yuan")), "manual"),
        input_ids=(),
        generated_at=NOW,
        deadline=NOW + timedelta(minutes=5),
        status="submitted",
        reason=None,
        environment="live",
        same_day_sellable=True,
    )
    with db.write() as tx:
        ledger.store.create_reservation(
            tx,
            Reservation("baseline-res", "baseline-order", PositionKey(uid, T0_ETF), Decimal("2505.00"), 0, "active"),
            plan,
        )
        ledger.store.record_fill_settlement(
            tx,
            unit_id=uid,
            unit_cash=Decimal(0),
            fill=Fill("baseline-fill", "baseline-order", "bf1", date(2026, 11, 23), 500, Decimal("2500.00")),
            fee=Decimal("5.00"),
            cost_removed=Decimal(0),
            new_lot=Lot(
                "baseline-lot",
                PositionKey(uid, T0_ETF),
                date(2026, 11, 23),
                500,
                Decimal("2500.00"),
                Decimal("5.00"),
                "baseline-fill",
                same_day_sellable=True,
            ),
            lot_consumptions=(),
            reserved_cash=Decimal(0),
            reserved_shares=0,
            reservation_status="consumed",
        )
        snapshot = AccountSnapshot(
            account_snapshot_id="snap-baseline",
            received_at=NOW,
            available_cash=Decimal("10000.00"),
            holdings=(AccountHolding(T0_ETF, shares=800, sellable_shares=500, frozen_sell_shares=0),),
            frozen_cash=Decimal(0),
            resource_revision=0,
        )
        ledger.establish_external_baseline(tx, snapshot)
        mature_ext = ledger.store.list_external_lots_for_consumption(tx, T0_ETF, date(2026, 11, 23), mature=True)
        immature_ext = ledger.store.list_external_lots_for_consumption(tx, T0_ETF, date(2026, 11, 23), mature=False)
        assert mature_ext == ()
        assert sum(lot.shares for lot in immature_ext) == 300


def _read_t0_position_metrics(scene: MatchingScene, uid: str) -> dict[str, float]:
    wf = scene.call("POST", "workflows", {"name": f"读取统计-{scene.clock.now().isoformat()}"})
    wid, rev = wf["workflow_id"], wf["revision_id"]
    saved = _save_graph(
        scene,
        wid,
        rev,
        {
            "pos": {"kind": "positions", "unit_ids": [uid]},
            "cmp": {
                "kind": "compute",
                "fields": [
                    {
                        "kind": "field",
                        "name": "今日买次数",
                        "unit": "number",
                        "value": {"kind": "field", "namespace": "trade", "field": "today_buy_count"},
                    },
                    {
                        "kind": "field",
                        "name": "今日卖次数",
                        "unit": "number",
                        "value": {"kind": "field", "namespace": "trade", "field": "today_sell_count"},
                    },
                    {
                        "kind": "field",
                        "name": "持仓天数",
                        "unit": "number",
                        "value": {"kind": "field", "namespace": "position", "field": "held_days"},
                    },
                    {
                        "kind": "field",
                        "name": "当前可卖",
                        "unit": "shares",
                        "value": {"kind": "field", "namespace": "position", "field": "sellable_shares"},
                    },
                ],
            },
        },
        [("pos", "cmp")],
        {"entry": ["pos"]},
    )
    rev = saved["revision_id"]
    scene.call("POST", f"workflows/{wid}/resume")
    scene.call("POST", f"workflows/{wid}/entries/entry/resume")
    rid = scene.run(wid, rev, advance_clock=False)
    members = scene.call("GET", f"runs/{rid}/nodes/cmp/ports/out/members")["items"]
    assert len(members) == 1
    return {cf["name"]: float(cf["value"]) for cf in members[0]["computed_fields"]}


def test_t0_intraday_buy_sell_counts_partial_fills_held_days_zero_and_rebalance_buy(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "t0_intraday_counts")
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.market_capability.t_plus_zero[T0_ETF] = True
    _configure_etf_book(scene, T0_ETF, "4.000")

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "T0日内统计", initial_cash="100000", max_holdings=2, fee_rule=ETF_FEE_RULE)
        uid = unit["unit_id"]

        _run_and_fill_sim_order(s, uid, T0_ETF, action="buy", price="4.000", shares=300, name="D1建仓300")

        next_day = datetime(2026, 11, 24, 10, 0, tzinfo=BEIJING)
        _configure_etf_book(s, T0_ETF, "5.000", shares=200, source_time=next_day)
        s.advance(next_day)
        assert _read_t0_position_metrics(s, uid) == {
            "今日买次数": 0.0,
            "今日卖次数": 0.0,
            "持仓天数": 1.0,
            "当前可卖": 300.0,
        }

        wf_b1 = s.call("POST", "workflows", {"name": "D2分笔买400"})
        saved_b1 = _save_graph(
            s,
            wf_b1["workflow_id"],
            wf_b1["revision_id"],
            {
                "secs": securities_node(T0_ETF),
                "buy": buy_node([uid], confirmation="manual", price="5.000", shares=400),
            },
            [("secs", "buy")],
            {"entry": ["secs"]},
        )
        s.call("POST", f"workflows/{wf_b1['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf_b1['workflow_id']}/entries/entry/resume")
        s.call(
            "PUT", f"workflows/{wf_b1['workflow_id']}/authorization", {"environment": "simulated", "authorized": True}
        )
        rid_b1 = s.run(wf_b1["workflow_id"], saved_b1["revision_id"])
        (batch_b1,) = s.call("GET", f"batches?run_id={rid_b1}")["items"]
        (plan_b1,) = s.call("GET", f"plans?batch_id={batch_b1['batch_id']}")["items"]
        order_b1 = s.call("POST", f"plans/{plan_b1['plan_id']}/confirm")
        for _ in range(2):
            s.asks[T0_ETF] = (BookLevel(1, Decimal("5.000"), Decimal(200)),)
            s.sequence[T0_ETF] = (s.sequence.get(T0_ETF) or 0) + 1
            s.source_time[T0_ETF] = s.clock.now() + timedelta(seconds=1)
            s.tick_market(T0_ETF)
        done_b1 = s.call("GET", f"orders/{order_b1['order_id']}")
        assert done_b1["termination"] == "filled" and done_b1["filled_shares"] == 400
        assert s.call("GET", f"orders/{order_b1['order_id']}/fills")["total"] == 2
        assert _read_t0_position_metrics(s, uid) == {
            "今日买次数": 1.0,
            "今日卖次数": 0.0,
            "持仓天数": 1.0,
            "当前可卖": 700.0,
        }

        wf_s1 = s.call("POST", "workflows", {"name": "D2分笔卖300"})
        sell_cfg = sell_node(confirmation="manual", price="5.100")
        sell_cfg["unit_scope"] = "fixed"
        sell_cfg["unit_ids"] = [uid]
        sell_cfg["sizing"] = {"mode": "fixed_shares", "value": {"kind": "constant", "value": 300, "unit": "shares"}}
        saved_s1 = _save_graph(
            s,
            wf_s1["workflow_id"],
            wf_s1["revision_id"],
            {"secs": securities_node(T0_ETF), "sell": sell_cfg},
            [("secs", "sell")],
            {"entry": ["secs"]},
        )
        s.call("POST", f"workflows/{wf_s1['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf_s1['workflow_id']}/entries/entry/resume")
        s.call(
            "PUT", f"workflows/{wf_s1['workflow_id']}/authorization", {"environment": "simulated", "authorized": True}
        )
        _configure_etf_book(s, T0_ETF, "5.100", shares=100)
        rid_s1 = s.run(wf_s1["workflow_id"], saved_s1["revision_id"])
        (batch_s1,) = s.call("GET", f"batches?run_id={rid_s1}")["items"]
        (plan_s1,) = s.call("GET", f"plans?batch_id={batch_s1['batch_id']}")["items"]
        order_s1 = s.call("POST", f"plans/{plan_s1['plan_id']}/confirm")
        for bid_shares in (100, 200):
            s.bids[T0_ETF] = (BookLevel(1, Decimal("5.100"), Decimal(bid_shares)),)
            s.sequence[T0_ETF] = (s.sequence.get(T0_ETF) or 0) + 1
            s.source_time[T0_ETF] = s.clock.now() + timedelta(seconds=1)
            s.tick_market(T0_ETF)
        done_s1 = s.call("GET", f"orders/{order_s1['order_id']}")
        assert done_s1["termination"] == "filled" and done_s1["filled_shares"] == 300
        assert s.call("GET", f"orders/{order_s1['order_id']}/fills")["total"] == 2
        assert _read_t0_position_metrics(s, uid) == {
            "今日买次数": 1.0,
            "今日卖次数": 1.0,
            "持仓天数": 0.0,
            "当前可卖": 400.0,
        }

        wf_reb = s.call("POST", "workflows", {"name": "D2调仓加仓200"})
        reb_cfg = {
            "kind": "trade",
            "action": "rebalance",
            "unit_scope": "fixed",
            "unit_ids": [uid],
            "sizing": {
                "mode": "target_shares",
                "value": {"kind": "constant", "value": 600, "unit": "shares"},
                "direction": "both",
            },
            "rule": {
                "priority": 1,
                "pricing": {"mode": "value", "value": {"kind": "constant", "value": 5.15, "unit": "yuan"}},
                "confirmation": "manual",
                "opening_auction": False,
                "closing_auction": False,
                "pre_submit": False,
            },
        }
        saved_reb = _save_graph(
            s,
            wf_reb["workflow_id"],
            wf_reb["revision_id"],
            {"secs": securities_node(T0_ETF), "reb": reb_cfg},
            [("secs", "reb")],
            {"entry": ["secs"]},
        )
        s.call("POST", f"workflows/{wf_reb['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf_reb['workflow_id']}/entries/entry/resume")
        s.call(
            "PUT", f"workflows/{wf_reb['workflow_id']}/authorization", {"environment": "simulated", "authorized": True}
        )
        _configure_etf_book(s, T0_ETF, "5.150", shares=1000)
        rid_reb = s.run(wf_reb["workflow_id"], saved_reb["revision_id"])
        (batch_reb,) = s.call("GET", f"batches?run_id={rid_reb}")["items"]
        (plan_reb,) = s.call("GET", f"plans?batch_id={batch_reb['batch_id']}")["items"]
        assert plan_reb["side"] == "buy" and plan_reb["shares"] == 200
        assert plan_reb["same_day_sellable"] is True
        order_reb = s.call("POST", f"plans/{plan_reb['plan_id']}/confirm")
        s.sequence[T0_ETF] = (s.sequence.get(T0_ETF) or 0) + 1
        s.source_time[T0_ETF] = s.clock.now() + timedelta(seconds=1)
        s.tick_market(T0_ETF)
        assert s.call("GET", f"orders/{order_reb['order_id']}")["termination"] == "filled"
        assert _read_t0_position_metrics(s, uid) == {
            "今日买次数": 2.0,
            "今日卖次数": 1.0,
            "持仓天数": 0.0,
            "当前可卖": 600.0,
        }

        _configure_etf_book(s, T0_ETF, "5.200", shares=1000)
        _run_and_fill_sim_order(s, uid, T0_ETF, action="sell", price="5.200", shares=100, name="D2第二笔卖100")
        assert _read_t0_position_metrics(s, uid) == {
            "今日买次数": 2.0,
            "今日卖次数": 2.0,
            "持仓天数": 0.0,
            "当前可卖": 500.0,
        }


def test_submission_refreshes_same_day_sellable_conservatively_when_facts_change(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "t0_submit_refresh")
    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    scene.market_capability.t_plus_zero[T0_ETF] = True
    _configure_etf_book(scene, T0_ETF, "5.000")

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "提交复核单元", initial_cash="50000", max_holdings=2, fee_rule=ETF_FEE_RULE)
        uid = unit["unit_id"]

        wf = s.call("POST", "workflows", {"name": "买入T0"})
        saved = _save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {
                "secs": securities_node(T0_ETF),
                "buy": buy_node([uid], confirmation="manual", price="5.000", shares=500),
            },
            [("secs", "buy")],
            {"entry": ["secs"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wf["workflow_id"], saved["revision_id"])
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        assert plan["same_day_sellable"] is True

        s.market_capability.t_plus_zero[T0_ETF] = None
        s.clear_market_facts_cache()
        s.advance(s.clock.now() + timedelta(seconds=10))
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        submitted_plan = s.call("GET", f"plans/{plan['plan_id']}")
        assert submitted_plan["same_day_sellable"] is False

        s.sequence[T0_ETF] = (s.sequence.get(T0_ETF) or 0) + 1
        s.source_time[T0_ETF] = s.clock.now() + timedelta(seconds=1)
        s.tick_market(T0_ETF)
        assert s.call("GET", f"orders/{order['order_id']}")["termination"] == "filled"

        (lot,) = s.call("GET", f"lots?unit_id={uid}")["items"]
        assert lot["same_day_sellable"] is False
        (pos,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos["shares"] == 500 and pos["sellable_shares"] == 0
