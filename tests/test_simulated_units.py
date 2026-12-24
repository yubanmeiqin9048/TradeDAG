from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from contracts.common import Rejected
from contracts.execution import Fill
from tests.test_ledger import plan
from tests.test_trading_journeys import Scene, source, trade

CONFIG = {"name": "试验", "max_holdings": 3, "max_single_position_pct": None}
SIM = {**CONFIG, "environment": "simulated"}


@contextmanager
def offline(path: Path):
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(path, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(
            app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
        ) as http,
    ):
        yield http


def test_create_multiple_simulated_units_without_terminal_and_keep_environment_fixed(tmp_path: Path) -> None:
    with offline(tmp_path) as http:
        assert http.post("units", json=CONFIG).is_error
        created = http.post("units", json=SIM)
        assert created.is_success, created.text
        first = created.json()
        assert first["environment"] == "simulated"
        assert first["config"] == {
            **CONFIG,
            "max_total_position_pct": "1",
            "default_trading_mode": "allow_all",
            "default_total_position_pct": None,
        }
        assert Decimal(first["cash"]) == 1_000_000 and first["occupied_holding_quota"] == 0
        second = http.post("units", json={**SIM, "initial_cash": "100.50"}).json()
        assert Decimal(second["cash"]) == Decimal("100.50") and first["unit_id"] != second["unit_id"]
        assert http.get("positions").json()["total"] == 0
        live = {**CONFIG, "environment": "live"}
        assert http.post("units", json={**live, "initial_cash": "100"}).is_error
        assert http.put("units/" + first["unit_id"], json=live).is_error
        assert http.get("units").json()["items"] == [first, second]


def test_simulation_copies_then_owns_its_fee_rule(tmp_path: Path) -> None:
    rule = {"commission_rate": "0.001", "minimum_commission": "6", "transfer_fee_rate": "0", "stamp_tax_rate": "0"}
    with offline(tmp_path) as http:
        assert http.put("account/fee-rule", json=rule).is_success
        first = http.post("units", json=SIM).json()
        path = "units/" + first["unit_id"]
        other = {**rule, "minimum_commission": "7"}
        assert http.put("account/fee-rule", json=other).is_success
        assert http.get(path).json()["fee_rule"] == rule
        custom = {**rule, "minimum_commission": "8"}
        assert http.put(path + "/fee-rule", json=custom).json()["fee_rule"] == custom
        assert http.post("units", json=SIM).json()["fee_rule"] == other
        live = http.post("units", json={**CONFIG, "environment": "live"}).json()
        assert http.put(f"units/{live['unit_id']}/fee-rule", json=custom).is_error
        assert http.get("account/fee-rule").json() == other


def test_copy_across_environments_and_archive_without_moving_cash(tmp_path: Path) -> None:
    with offline(tmp_path) as http:
        sim = http.post("units", json={**SIM, "initial_cash": "321"}).json()
        path = "units/" + sim["unit_id"]
        live = http.post(path + "/copy", json={"environment": "live", "name": "实盘副本"}).json()
        assert live["config"] == {
            **CONFIG,
            "name": "实盘副本",
            "max_total_position_pct": "1",
            "default_trading_mode": "allow_all",
            "default_total_position_pct": None,
        }
        assert live["environment"] == "live" and live["cash"] == "0" and live["fee_rule"] is None
        target = {"environment": "simulated", "name": "新实验"}
        copied = http.post(f"units/{live['unit_id']}/copy", json=target).json()
        assert copied["environment"] == "simulated" and Decimal(copied["cash"]) == 1_000_000
        assert http.post(path + "/archive").json()["archived"]
        assert http.get(path).json()["cash"] == "321"
        assert http.put(path + "/fee-rule", json=sim["fee_rule"]).is_error


def test_simulated_assets_stay_out_of_live_reconciliation_and_terminal(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as scene:
        scene.setup_unit("实盘", "1000")
        unassigned = scene.call("GET", "account/unassigned")
        before = scene.call("GET", "account/resources")
        with patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal:
            sim = scene.call("POST", "units", SIM)
            path = "units/" + sim["unit_id"]
            assert scene.call("GET", "account/resources") == before
            assert scene.call("GET", "account/unassigned") == unassigned
            assert scene.http.post(path + "/return-cash", json={"amount": "10"}).is_error
            allocation = {
                "unit_id": sim["unit_id"],
                "account_snapshot_id": unassigned["account_snapshot_id"],
                "cash": "1",
            }
            assert scene.http.post("allocations", json={**allocation, "lots": []}).json()["code"] == "blocked"
            terminal.assert_not_called()
            assert not scene.window.commands
        assert scene.call("POST", "account/refresh")["complete"]
        assert Decimal(scene.call("GET", "account/unassigned")["cash"]) == 59_000
        assert not scene.call("GET", path)["blockers"]


def test_adjustments_exclude_principal_from_profit_across_reopen(tmp_path: Path) -> None:
    with offline(tmp_path) as http:
        unit = http.post("units", json={**SIM, "initial_cash": "500"}).json()
        path = "units/" + unit["unit_id"]
        cycle = {"cycle_id": unit["cycle_id"]}
        for amount in ("100.23", "-300"):
            assert http.post(path + "/adjustments", json={**cycle, "amount": amount}).is_success
        for invalid in ("0", "0.001", "-300.24"):
            assert http.post(path + "/adjustments", json={**cycle, "amount": invalid}).is_error
    with offline(tmp_path) as http:
        assert http.get(path).json()["cash"] == "300.23"
        (current,) = http.get(path + "/cycles").json()["items"]
        assert current["cycle_id"] == unit["cycle_id"] and current["initial_cash"] == "500"
        assert current["net_adjustment"] == "-199.77" and Decimal(current["realized_pnl"]) == 0
        assert [(a["amount"], a["balance"]) for a in current["adjustments"]] == [
            ("100.23", "600.23"),
            ("-300", "300.23"),
        ]


def test_withdrawal_cannot_touch_a_simulated_buy_reservation(tmp_path: Path) -> None:
    with offline(tmp_path) as http:
        unit = http.post("units", json={**SIM, "initial_cash": "4000"}).json()
        path = "units/" + unit["unit_id"]
        ledger = http.app.state.ledger
        fixed = replace(plan(unit["unit_id"]), cycle_id=unit["cycle_id"])
        with ledger.uow.write() as tx:
            ledger.reserve(tx, "buy", fixed, None)
        assert Decimal(http.get(path).json()["reserved_cash"]) == 3006
        withdrawal = {"cycle_id": unit["cycle_id"], "amount": "-994.01"}
        assert http.post(path + "/adjustments", json=withdrawal).json()["code"] == "insufficient_assets"
        result = http.post(path + "/adjustments", json={**withdrawal, "amount": "-994"}).json()
        assert result["cash"] == "3006"
        assert http.post(path + "/archive").is_error


def test_reset_closes_only_target_and_guards_new_cycle_from_old_plans_and_fills(tmp_path: Path) -> None:
    with offline(tmp_path) as http:
        unit = http.post("units", json=SIM).json()
        other = http.post("units", json=SIM).json()
        path = "units/" + unit["unit_id"]
        ledger = http.app.state.ledger
        fixed = replace(plan(unit["unit_id"]), cycle_id=unit["cycle_id"])
        trade = Fill("partial", "order", "", fixed.generated_at.date(), 100, Decimal(1000))
        with ledger.uow.write() as tx:
            ledger.reserve(tx, "order", fixed, None)
            ledger.apply_fill(tx, fixed, trade, 0, Decimal(0))
        assert http.get("positions").json()["total"] == 1
        request = {"cycle_id": unit["cycle_id"], "initial_cash": "2000"}
        fresh = http.post(path + "/reset", json=request).json()
        assert fresh["unit_id"] == unit["unit_id"] and fresh["cycle_id"] != unit["cycle_id"]
        assert fresh["effective_trading_mode"] == "paused"
        assert fresh["manual_override"]["locked_today"] is True
        assert fresh["cash"] == "2000" and fresh["reserved_cash"] == "0"
        assert fresh["occupied_holding_quota"] == 0 and http.get("positions").json()["total"] == 0
        assert http.get("reservations?order_id=order").json()["items"][0]["status"] == "released"
        assert http.get("units/" + other["unit_id"]).json() == other
        assert http.post(path + "/reset", json=request).is_error
        assert http.post(path + "/adjustments", json={"cycle_id": unit["cycle_id"], "amount": "1"}).is_error
        new_plan = replace(fixed, cycle_id=fresh["cycle_id"], plan_id="next", shares=100)
        with pytest.raises(Rejected), ledger.uow.write() as tx:
            ledger.reserve(tx, "new", new_plan, None)
    with offline(tmp_path) as http:
        ledger = http.app.state.ledger
        assert http.get(path).json() == fresh
        assert http.post(path + "/resume", json={"cycle_id": fresh["cycle_id"]}).status_code in (404, 405)
        resumed = http.delete(path + "/risk/override").json()
        assert resumed["effective_trading_mode"] == "allow_all" and resumed["manual_override"] is None
        with pytest.raises(Rejected), ledger.uow.write() as tx:
            ledger.reserve(tx, "old", replace(fixed, plan_id="stale", shares=100), None)
        with pytest.raises(Rejected), ledger.uow.write() as tx:
            ledger.apply_fill(tx, fixed, replace(trade, fill_id="late"), 100, Decimal(1000))
        assert http.get(path).json()["cash"] == "2000"
        with ledger.uow.write() as tx:
            ledger.reserve(tx, "new", new_plan, None)
        assert http.get(path).json()["reserved_cash"] == "1006"


def test_compare_cycle_trades_and_net_profit_after_reopening(tmp_path: Path) -> None:
    with offline(tmp_path) as http:
        unit = http.post("units", json={**SIM, "initial_cash": "5000"}).json()
        path = "units/" + unit["unit_id"]
        cycle = {"cycle_id": unit["cycle_id"]}
        ledger = http.app.state.ledger
        buy = replace(plan(unit["unit_id"], shares=100, fee="5"), **cycle)
        sell = replace(buy, plan_id="sell", side="sell", limit_price=Decimal(11))
        with ledger.uow.write() as tx:
            for fixed, day, amount in ((buy, 4, 1000), (sell, 5, 1100)):
                fill = Fill(fixed.side, fixed.plan_id, "", date(2024, 3, day), 100, Decimal(amount))
                ledger.reserve(tx, fill.order_id, fixed, None)
                ledger.apply_fill(tx, fixed, fill, 0, Decimal(0))
        assert http.post(path + "/adjustments", json={**cycle, "amount": "300"}).is_success
        assert http.post(path + "/reset", json={**cycle, "initial_cash": "700"}).is_success
    with offline(tmp_path) as http:
        new, old = http.get(path + "/cycles").json()["items"]
        assert Decimal(old["cash"]) == Decimal("5388.90") and old["ended_at"]
        assert Decimal(old["realized_pnl"]) == Decimal("88.90")
        assert [(t["side"], t["shares"], Decimal(t["amount"])) for t in old["trades"]] == [
            ("buy", 100, 1000),
            ("sell", 100, 1100),
        ]
        assert new["trades"] == [] and Decimal(new["realized_pnl"]) == 0


def test_paused_simulation_cannot_submit_a_new_plan_to_live_account(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as scene:
        scene.setup_unit("实盘", "1000")
        sim = scene.call("POST", "units", SIM)
        path = "units/" + sim["unit_id"]
        scene.call("POST", path + "/reset", {"cycle_id": sim["cycle_id"], "initial_cash": "5000"})
        wid, rev = scene.graph({"source": source("auction_long"), "buy": trade(sim["unit_id"])}, [("source", "buy")])
        with patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal:
            run_id = scene.run(wid, rev)
            assert scene.call("GET", "plans?status=pending")["items"] == []
            (batch,) = scene.call("GET", f"batches?run_id={run_id}")["items"]
            skips = scene.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
            assert any("暂停委托" in skip["reason"] for skip in skips)
            assert scene.call("GET", "orders")["total"] == 0
            terminal.assert_not_called()
            assert not scene.window.commands


def test_reset_invalidates_only_target_plans_and_preserves_workflow_reference(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as scene:
        scene.setup_unit("实盘", "1000")
        sim = scene.call("POST", "units", SIM)
        path = "units/" + sim["unit_id"]
        wid, rev = scene.graph({"source": source("auction_long"), "buy": trade(sim["unit_id"])}, [("source", "buy")])
        scene.run(wid, rev)
        pending = scene.call("GET", "plans?status=pending")["items"]
        assert pending and pending[0]["cycle_id"] == sim["cycle_id"]
        resources = scene.call("GET", f"plans/{pending[0]['plan_id']}/resources")
        assert resources["account_baseline"] is None and resources["account_available_cash"] is None
        assert Decimal(resources["unit_available_cash"]) == 1_000_000
        with patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal:
            fresh = scene.call("POST", path + "/reset", {"cycle_id": sim["cycle_id"], "initial_cash": "5000"})
            assert scene.call("GET", "plans?status=pending")["total"] == 0
            assert fresh["effective_trading_mode"] == "paused"
            scene.call("DELETE", path + "/risk/override")
            assert scene.http.post(f"plans/{pending[0]['plan_id']}/confirm").is_error
            assert scene.call("GET", "orders")["total"] == 0
            scene.run(wid, rev)
            new = scene.call("GET", "plans?status=pending")["items"]
            assert new and new[0]["cycle_id"] == fresh["cycle_id"]
            terminal.assert_not_called()
