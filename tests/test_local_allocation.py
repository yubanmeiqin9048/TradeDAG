from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event

import pytest

from app.plugin_api import ConfigValue, PluginContext, Problem, Rejected, Security
from app.plugin_api.terminal import AccountEvidence, ActivityEvidence, ReconciliationEvidence, StopSignal
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_trading_journeys import Scene, source, trade


def _scene(path: Path, *, pause: tuple[Event, Event, Event] | None = None) -> tuple[Scene, list[str]]:
    scene = Scene(path)
    reads: list[str] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
            reads.append("account")
            return super().account(deadline, stop=stop)

        def activity(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ActivityEvidence:
            reads.append("activity")
            return super().activity(start_date, end_date, deadline, stop=stop)

        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            reads.append("reconciliation")
            if pause is not None and pause[0].is_set():
                pause[1].set()
                assert pause[2].wait(4)
            return super().reconciliation(start_date, end_date, deadline, stop=stop)

    scene.plugin = CountingPlugin
    return scene, reads


def test_planning_and_reading_use_local_positions_cash_and_market(tmp_path: Path) -> None:
    scene, reads = _scene(tmp_path / "live")
    scene.auction_codes = ["000002"]
    scene.window.holdings = (position_fact("000001", "SZ", 100, 100),)
    with scene.open():
        unit = scene.setup_unit(
            "甲",
            2005,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 100,
                    "amount": 700,
                    "fee": 0,
                    "bought": "2026-11-19",
                }
            ],
        )
        use = scene.formula("持仓成本价+持有交易日数")
        graph = scene.graph(
            {
                "source": source("auction_long"),
                "positions": {"kind": "positions", "unit_ids": [unit]},
                "sort": {
                    "kind": "sort",
                    "method": "single",
                    "terms": [
                        {
                            "value": {"kind": "formula", "use": use, "output": "值"},
                            "direction": "ascending",
                            "weight": 1,
                        }
                    ],
                },
                "buy": trade(unit),
                "sell": trade(),
            },
            [("source", "buy"), ("positions", "sort"), ("sort", "sell")],
        )
        saved = scene.call("GET", "account")
        seen = reads.copy()
        scene.window.holdings = ()
        scene.window.available_cash = Decimal(0)

        rid = scene.run(*graph)
        (member,) = scene.call("GET", f"runs/{rid}/nodes/sort/ports/out/members")["items"]
        assert [h["unit_id"] for h in member["holdings"]] == [unit] and member["score"] == 8
        plans = {plan["side"]: plan for plan in scene.call("GET", "plans")["items"]}
        assert {side: (plan["shares"], plan["limit_price"]) for side, plan in plans.items()} == {
            "buy": (200, "10"),
            "sell": (100, "10"),
        }
        assert "auction_long" in scene.requests
        for plan in plans.values():
            assert scene.call("GET", f"plans/{plan['plan_id']}") == plan
            assert (
                scene.call("GET", f"plans/{plan['plan_id']}/resources")["account_baseline"]["snapshot_received_at"]
                == saved["received_at"]
            )
        assert scene.call("GET", "account") == saved
        assert scene.call("GET", "positions")["items"][0]["shares"] == 100
        assert reads == seen


def test_preview_uses_saved_attribution_after_day_changes(tmp_path: Path) -> None:
    scene, reads = _scene(tmp_path / "live")
    with scene.open():
        unit = scene.setup_unit("甲", 2005)
        saved = scene.call("GET", "account")
        scene.clock.at += timedelta(days=1)
        scene.window.available_cash = Decimal(0)
        seen = reads.copy()

        assets = scene.call("GET", "account/unassigned")
        preview = scene.call(
            "POST",
            "allocations",
            {"unit_id": unit, "account_snapshot_id": assets["account_snapshot_id"], "cash": "3000", "lots": []},
        )
        assert assets["snapshot_received_at"] == preview["snapshot_received_at"] == saved["received_at"]
        assert Decimal(assets["cash"]) == 57995
        assert preview["status"] == "preview"
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 2005
        assert reads == seen


def test_confirmation_books_external_trade_before_rejecting_changed_cash(tmp_path: Path) -> None:
    scene, reads = _scene(tmp_path / "live")
    with scene.open():
        unit = scene.setup_unit("甲", 2005)
        assets = scene.call("GET", "account/unassigned")
        preview = scene.call(
            "POST",
            "allocations",
            {"unit_id": unit, "account_snapshot_id": assets["account_snapshot_id"], "cash": "57500", "lots": []},
        )
        scene.clock.at += timedelta(seconds=1)
        day = scene.clock.now().strftime("%Y%m%d")
        scene.window.fills = (
            replace(
                fill_fact(
                    "000001", "SZ", "买入", "0077", day, filled_day=day, identity="manual", quantity=100, amount=1000
                ),
                occurred_at=scene.clock.now(),
            ),
        )
        scene.window.holdings = (position_fact("000001", "SZ", 100, 0),)
        scene.window.available_cash = Decimal(58995)
        seen = len(reads)

        rejected = scene.http.post(f"allocations/{preview['allocation_id']}/confirm")
        assert rejected.status_code == 409 and rejected.json()["code"] == "insufficient_assets"
        assert reads[seen:] == ["reconciliation", "activity", "account"]
        assert scene.call("GET", "account/reconciliation")["complete"]
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 2005
        (manual,) = scene.call("GET", "account/external-trades")["items"]
        assert manual["contract_number"] == "0077"
        updated = scene.call("GET", "account/unassigned")
        assert Decimal(updated["cash"]) == 56990
        assert updated["holdings"][0]["shares"] == 100


def test_two_confirmations_share_refresh_and_recheck_latest_ownership(tmp_path: Path) -> None:
    pause, entered, release = Event(), Event(), Event()
    scene, reads = _scene(tmp_path / "live", pause=(pause, entered, release))
    with scene.open(), ThreadPoolExecutor(max_workers=3) as pool:
        first = scene.setup_unit("甲", 10000)
        second = scene.call("POST", "units", {"environment": "live", "name": "乙", "max_holdings": 2})["unit_id"]
        assets = scene.call("GET", "account/unassigned")
        paths = []
        for unit in (first, second):
            preview = scene.call(
                "POST",
                "allocations",
                {"unit_id": unit, "account_snapshot_id": assets["account_snapshot_id"], "cash": "30000", "lots": []},
            )
            paths.append(f"allocations/{preview['allocation_id']}/confirm")
        seen = len(reads)
        pause.set()
        refresh = pool.submit(scene.call, "POST", "account/refresh")
        try:
            assert entered.wait(3)
            confirmations = [pool.submit(scene.http.post, path) for path in paths]
            for confirmation in confirmations:
                with pytest.raises(TimeoutError):
                    confirmation.result(timeout=0.1)
        finally:
            release.set()
        assert refresh.result(timeout=5)["complete"]
        results = [confirmation.result(timeout=5) for confirmation in confirmations]
        assert sorted(response.status_code for response in results) == [200, 409]
        winner, loser = (first, second) if results[0].is_success else (second, first)
        assert next(r for r in results if not r.is_success).json()["code"] == "insufficient_assets"
        assert Decimal(scene.call("GET", f"units/{winner}")["cash"]) == (40000 if winner == first else 30000)
        assert Decimal(scene.call("GET", f"units/{loser}")["cash"]) == (10000 if loser == first else 0)
        assert Decimal(scene.call("GET", "account/unassigned")["cash"]) == 20000
        assert reads[seen:] == ["reconciliation", "activity", "account"]


def test_failed_confirmation_preserves_preview_until_evidence_recovers(tmp_path: Path) -> None:
    scene, reads = _scene(tmp_path / "live")
    with scene.open():
        unit = scene.setup_unit("甲", 1000)
        assets = scene.call("GET", "account/unassigned")
        preview = scene.call(
            "POST",
            "allocations",
            {"unit_id": unit, "account_snapshot_id": assets["account_snapshot_id"], "cash": "1234", "lots": []},
        )
        path = f"allocations/{preview['allocation_id']}/confirm"
        scene.window.account_id = "unexpected"

        rejected = scene.http.post(path)
        assert rejected.status_code == 503
        assert "账户" in rejected.json()["message"]
        assert not scene.call("GET", "account/reconciliation")["complete"]
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 1000
        assert Decimal(scene.call("GET", "account/unassigned")["cash"]) == 59000

        scene.window.account_id = "test"
        confirmed = scene.call("POST", path)
        seen = reads.copy()
        assert confirmed["status"] == "confirmed" and confirmed["allocation"] == preview["allocation"]
        assert scene.call("POST", path) == confirmed
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 2234
        assert reads == seen


def test_fixed_plan_keeps_original_quantity_and_price_after_external_fill(tmp_path: Path) -> None:
    scene, _ = _scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002"]
    with scene.open():
        unit = scene.setup_unit("甲", 60000)
        graph = scene.graph({"source": source("auction_long"), "buy": trade(unit, shares=2900)}, [("source", "buy")])
        scene.run(*graph)
        path = next(
            f"plans/{plan['plan_id']}"
            for plan in scene.call("GET", "plans")["items"]
            if plan["position"]["security"]["code"] == "000002"
        )
        original = scene.call("GET", path)
        assert original["generated_at"] < original["deadline"]
        assert original["shares"] == 2900

        scene.clock.at += timedelta(seconds=1)
        day = scene.clock.now().strftime("%Y%m%d")
        scene.window.fills = (
            replace(
                fill_fact(
                    "000001", "SZ", "买入", "0091", day, filled_day=day, identity="manual", quantity=1000, amount=10000
                ),
                occurred_at=scene.clock.now(),
            ),
        )
        scene.window.available_cash = Decimal(49990)
        scene.window.holdings = (position_fact("000001", "SZ", 1000, 0),)
        assert scene.call("POST", "account/refresh")["complete"]
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 49990
        assert scene.call("GET", path) == original
        scene.call("POST", path + "/confirm")
        assert scene.window.commands == ["buy 000002 10.00 2900 -notip"]


def test_live_etf_external_t0_roundtrip_reconciles_offline_while_stock_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, _ = _scene(tmp_path / "live")
    with scene.open():
        unit = scene.setup_unit("甲", 10000)

        def offline_market(*_args, **_kwargs):
            raise Rejected(Problem("read_failed", "行情插件离线"))

        monkeypatch.setattr(scene.market_capability, "facts", offline_market)
        monkeypatch.setattr(scene.market_capability, "quote", offline_market)
        calls_before = len(scene.market_capability.calls)

        day = scene.clock.now().strftime("%Y%m%d")
        t1 = scene.clock.now() + timedelta(seconds=1)
        t2 = scene.clock.now() + timedelta(seconds=2)
        scene.clock.at = t2
        scene.window.fills = (
            replace(
                fill_fact(
                    "513050", "SH", "买入", "E101", day, filled_day=day, identity="eb1", quantity=200, amount=240
                ),
                occurred_at=t1,
            ),
            replace(
                fill_fact(
                    "513050", "SH", "卖出", "E102", day, filled_day=day, identity="es1", quantity=200, amount=250
                ),
                occurred_at=t2,
            ),
        )
        scene.window.holdings = ()
        scene.window.available_cash = Decimal(60000)

        refreshed = scene.call("POST", "account/refresh")
        assert refreshed["complete"] is True
        assert len(scene.market_capability.calls) == calls_before
        trades = scene.call("GET", "account/external-trades")["items"]
        assert [item["contract_number"] for item in trades] == ["E102", "E101"]
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == Decimal(10000)
        assert Decimal(scene.call("GET", "account/unassigned")["cash"]) == Decimal(50000)

        t3 = t2 + timedelta(seconds=1)
        t4 = t2 + timedelta(seconds=2)
        scene.clock.at = t4
        scene.window.fills += (
            replace(
                fill_fact(
                    "000001", "SZ", "买入", "S201", day, filled_day=day, identity="sb1", quantity=100, amount=1000
                ),
                occurred_at=t3,
            ),
            replace(
                fill_fact(
                    "000001", "SZ", "卖出", "S202", day, filled_day=day, identity="ss1", quantity=100, amount=1000
                ),
                occurred_at=t4,
            ),
        )
        scene.window.available_cash = Decimal(59989)

        blocked = scene.call("POST", "account/refresh")
        assert blocked["complete"] is False
        assert "不可卖" in (blocked["checks"]["activity"]["reason"] or "")


def test_live_workbench_etf_sell_and_unit_external_sell_reconcile_same_day_lots_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, _ = _scene(tmp_path / "live")
    etf = Security("SH", "513050")
    etf_unknown = Security("SZ", "159941")
    scene.market_capability.t_plus_zero[etf] = True
    scene.market_capability.t_plus_zero[etf_unknown] = None
    scene.window.holdings = (
        position_fact("513050", "SH", 100, 100),
        position_fact("159941", "SZ", 100, 100),
    )
    with scene.open():
        unit = scene.setup_unit(
            "甲",
            10000,
            [
                {
                    "security": {"market": "SH", "code": "513050"},
                    "shares": 100,
                    "amount": 900,
                    "fee": 5,
                    "bought": "2026-11-19",
                },
                {
                    "security": {"market": "SZ", "code": "159941"},
                    "shares": 100,
                    "amount": 1000,
                    "fee": 5,
                    "bought": "2026-11-19",
                },
            ],
        )
        scene.auction_codes = ["513050", "159941"]
        buy_graph = scene.graph(
            {"source": source("auction_long"), "buy": trade(unit, shares=100)},
            [("source", "buy")],
        )
        scene.run(*buy_graph)
        buy_plans = {p["position"]["security"]["code"]: p for p in scene.call("GET", "plans")["items"]}
        buy_513 = scene.call("POST", f"plans/{buy_plans['513050']['plan_id']}/confirm")
        buy_159 = scene.call("POST", f"plans/{buy_plans['159941']['plan_id']}/confirm")

        day = scene.clock.now().strftime("%Y%m%d")
        t1 = scene.clock.now() + timedelta(seconds=1)
        scene.clock.at = t1
        scene.window.orders = (
            order_fact(
                "513050",
                "SH",
                "买入",
                buy_513["external_order_id"],
                day,
                quantity=100,
                filled=100,
                price="10.000",
                status="已成",
                cancelled=0,
                amount=1000,
            ),
            order_fact(
                "159941",
                "SZ",
                "买入",
                buy_159["external_order_id"],
                day,
                quantity=100,
                filled=100,
                price="10.000",
                status="已成",
                cancelled=0,
                amount=1000,
            ),
        )
        scene.window.fills = (
            replace(
                fill_fact(
                    "513050",
                    "SH",
                    "买入",
                    buy_513["external_order_id"],
                    day,
                    filled_day=day,
                    identity="fb-513",
                    quantity=100,
                    amount=1000,
                ),
                occurred_at=t1,
            ),
            replace(
                fill_fact(
                    "159941",
                    "SZ",
                    "买入",
                    buy_159["external_order_id"],
                    day,
                    filled_day=day,
                    identity="fb-159",
                    quantity=100,
                    amount=1000,
                ),
                occurred_at=t1,
            ),
        )
        scene.window.holdings = (
            position_fact("513050", "SH", 200, 200),
            position_fact("159941", "SZ", 200, 200),
        )
        scene.window.available_cash = Decimal(57990)
        assert scene.call("POST", "account/refresh")["complete"] is True

        sell_graph = scene.graph(
            {"positions": {"kind": "positions", "unit_ids": [unit]}, "sell": trade()},
            [("positions", "sell")],
        )
        scene.run(*sell_graph)
        sell_plans = {
            p["position"]["security"]["code"]: p for p in scene.call("GET", "plans")["items"] if p["side"] == "sell"
        }
        assert sell_plans["513050"]["shares"] == 200
        sell_513 = scene.call("POST", f"plans/{sell_plans['513050']['plan_id']}/confirm")

        def offline_market(*_args, **_kwargs):
            raise Rejected(Problem("read_failed", "行情插件离线"))

        monkeypatch.setattr(scene.market_capability, "facts", offline_market)
        monkeypatch.setattr(scene.market_capability, "quote", offline_market)
        calls_before = len(scene.market_capability.calls)

        t2 = t1 + timedelta(seconds=1)
        scene.clock.at = t2
        scene.window.orders += (
            order_fact(
                "513050",
                "SH",
                "卖出",
                sell_513["external_order_id"],
                day,
                quantity=200,
                filled=200,
                price="10.000",
                status="已成",
                cancelled=0,
                amount=2000,
            ),
        )
        scene.window.fills += (
            replace(
                fill_fact(
                    "513050",
                    "SH",
                    "卖出",
                    sell_513["external_order_id"],
                    day,
                    filled_day=day,
                    identity="fs-513",
                    quantity=200,
                    amount=2000,
                ),
                occurred_at=t2,
            ),
            replace(
                fill_fact(
                    "159941",
                    "SZ",
                    "卖出",
                    "EXT-159",
                    day,
                    filled_day=day,
                    identity="fs-ext-159",
                    quantity=150,
                    amount=1500,
                ),
                occurred_at=t2,
            ),
        )
        scene.window.holdings = (position_fact("159941", "SZ", 50, 50),)
        scene.window.available_cash = Decimal(61480)

        reconciled = scene.call("POST", "account/refresh")
        assert reconciled["complete"] is True
        assert len(scene.market_capability.calls) == calls_before
        positions = {p["position"]["security"]["code"]: p for p in scene.call("GET", "positions")["items"]}
        assert "513050" not in positions
        assert positions["159941"]["shares"] == 50
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == Decimal(11480)


def test_same_day_unallocated_etf_allocation_before_and_after_baseline_and_immediate_sell(tmp_path: Path) -> None:
    scene, _ = _scene(tmp_path / "live")
    scene.window.holdings = (
        position_fact("513050", "SH", 200, 200),
        position_fact("000002", "SZ", 100, 100),
    )
    with scene.open():
        unit = scene.setup_unit("甲", 10000)
        scene.call("PUT", f"units/{unit}", {"name": "甲", "max_holdings": 5})
        today_iso = scene.clock.now().date().isoformat()

        assets = scene.call("GET", "account/unassigned")
        pre_baseline_preview = scene.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "account_snapshot_id": assets["account_snapshot_id"],
                "cash": "0",
                "lots": [
                    {
                        "security": {"market": "SH", "code": "513050"},
                        "shares": 200,
                        "amount": "240",
                        "fee": "5",
                        "bought": today_iso,
                    }
                ],
            },
        )
        confirmed_before = scene.call("POST", f"allocations/{pre_baseline_preview['allocation_id']}/confirm")
        assert confirmed_before["status"] == "confirmed"

        day = scene.clock.now().strftime("%Y%m%d")
        t1 = scene.clock.now() + timedelta(seconds=1)
        scene.clock.at = t1
        scene.window.fills = (
            replace(
                fill_fact(
                    "159941", "SZ", "买入", "M159", day, filled_day=day, identity="m-159", quantity=300, amount=3000
                ),
                occurred_at=t1,
            ),
            replace(
                fill_fact(
                    "510300", "SH", "买入", "M510", day, filled_day=day, identity="m-510", quantity=200, amount=800
                ),
                occurred_at=t1,
            ),
        )
        scene.window.holdings = (
            position_fact("513050", "SH", 200, 200),
            position_fact("000002", "SZ", 100, 100),
            position_fact("159941", "SZ", 300, 300),
            position_fact("510300", "SH", 200, 0),
        )
        scene.window.available_cash = Decimal(56190)
        assert scene.call("POST", "account/refresh")["complete"] is True

        refreshed_assets = scene.call("GET", "account/unassigned")
        stock_rejected = scene.http.post(
            "allocations",
            json={
                "unit_id": unit,
                "account_snapshot_id": refreshed_assets["account_snapshot_id"],
                "cash": "0",
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "000002"},
                        "shares": 100,
                        "amount": "1000",
                        "fee": "5",
                        "bought": today_iso,
                    }
                ],
            },
        )
        assert stock_rejected.status_code == 409 and stock_rejected.json()["code"] == "insufficient_assets"

        post_baseline_preview = scene.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "account_snapshot_id": refreshed_assets["account_snapshot_id"],
                "cash": "0",
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "159941"},
                        "shares": 300,
                        "amount": "3000",
                        "fee": "5",
                        "bought": today_iso,
                    },
                    {
                        "security": {"market": "SH", "code": "510300"},
                        "shares": 200,
                        "amount": "800",
                        "fee": "5",
                        "bought": today_iso,
                    },
                ],
            },
        )
        confirmed_after = scene.call("POST", f"allocations/{post_baseline_preview['allocation_id']}/confirm")
        assert confirmed_after["status"] == "confirmed"

        positions = {p["position"]["security"]["code"]: p for p in scene.call("GET", "positions")["items"]}
        assert (positions["513050"]["shares"], positions["513050"]["sellable_shares"]) == (200, 200)
        assert (positions["159941"]["shares"], positions["159941"]["sellable_shares"]) == (300, 300)
        assert (positions["510300"]["shares"], positions["510300"]["sellable_shares"]) == (200, 0)

        sell_graph = scene.graph(
            {"positions": {"kind": "positions", "unit_ids": [unit]}, "sell": trade()},
            [("positions", "sell")],
        )
        scene.run(*sell_graph)
        plans = {p["position"]["security"]["code"]: p for p in scene.call("GET", "plans")["items"]}
        assert set(plans) == {"513050", "159941"}
        assert plans["513050"]["shares"] == 200
        assert plans["159941"]["shares"] == 300
        scene.call("POST", f"plans/{plans['159941']['plan_id']}/confirm")
        assert scene.window.commands == ["sell 159941 10.00 300 -notip"]


def test_same_day_t0_etf_allocation_keeps_account_resources_neutral_under_sell_reservation(tmp_path: Path) -> None:
    scene, _ = _scene(tmp_path / "live")
    scene.window.holdings = (position_fact("513050", "SH", 200, 200),)
    with scene.open():
        unit = scene.setup_unit("甲", 10000)
        scene.call("PUT", f"units/{unit}", {"name": "甲", "max_holdings": 5})
        today_iso = scene.clock.now().date().isoformat()

        assets = scene.call("GET", "account/unassigned")
        pre_preview = scene.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "account_snapshot_id": assets["account_snapshot_id"],
                "cash": "0",
                "lots": [
                    {
                        "security": {"market": "SH", "code": "513050"},
                        "shares": 200,
                        "amount": "240",
                        "fee": "5",
                        "bought": today_iso,
                    }
                ],
            },
        )
        assert scene.call("POST", f"allocations/{pre_preview['allocation_id']}/confirm")["status"] == "confirmed"

        day = scene.clock.now().strftime("%Y%m%d")
        t1 = scene.clock.now() + timedelta(seconds=1)
        scene.clock.at = t1
        scene.window.fills = (
            replace(
                fill_fact(
                    "159941", "SZ", "买入", "M159", day, filled_day=day, identity="m-159", quantity=300, amount=3000
                ),
                occurred_at=t1,
            ),
        )
        scene.window.holdings = (
            position_fact("513050", "SH", 200, 200),
            position_fact("159941", "SZ", 300, 300),
        )
        scene.window.available_cash = Decimal(56995)
        assert scene.call("POST", "account/refresh")["complete"] is True

        refreshed_assets = scene.call("GET", "account/unassigned")
        post_preview = scene.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "account_snapshot_id": refreshed_assets["account_snapshot_id"],
                "cash": "0",
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "159941"},
                        "shares": 300,
                        "amount": "3000",
                        "fee": "5",
                        "bought": today_iso,
                    }
                ],
            },
        )
        assert scene.call("POST", f"allocations/{post_preview['allocation_id']}/confirm")["status"] == "confirmed"

        before_sell = {h["security"]["code"]: h for h in scene.call("GET", "account/resources")["holdings"]}
        assert (before_sell["513050"]["shares"], before_sell["513050"]["sellable_shares"]) == (200, 200)
        assert (before_sell["159941"]["shares"], before_sell["159941"]["sellable_shares"]) == (300, 300)

        sell_graph = scene.graph(
            {"positions": {"kind": "positions", "unit_ids": [unit]}, "sell": trade()},
            [("positions", "sell")],
        )
        run_1 = scene.run(*sell_graph)
        (batch_1,) = scene.call("GET", f"batches?run_id={run_1}")["items"]
        plans_1 = {
            p["position"]["security"]["code"]: p
            for p in scene.call("GET", f"plans?batch_id={batch_1['batch_id']}")["items"]
        }
        before_plan_resources = scene.call("GET", f"plans/{plans_1['159941']['plan_id']}/resources")
        assert before_plan_resources["unit_sellable_shares"] == 300
        assert before_plan_resources["account_sellable_shares"] == 300

        scene.call("POST", f"plans/{plans_1['513050']['plan_id']}/confirm")
        scene.call("POST", f"plans/{plans_1['159941']['plan_id']}/confirm")
        assert scene.window.commands == [
            "sell 513050 10.00 200 -notip",
            "sell 159941 10.00 300 -notip",
        ]

        after_sell = {h["security"]["code"]: h for h in scene.call("GET", "account/resources")["holdings"]}
        assert (after_sell["513050"]["shares"], after_sell["513050"]["sellable_shares"]) == (200, 0)
        assert (after_sell["159941"]["shares"], after_sell["159941"]["sellable_shares"]) == (300, 0)

        after_plan_resources = scene.call("GET", f"plans/{plans_1['159941']['plan_id']}/resources")
        assert after_plan_resources["unit_sellable_shares"] == 0
        assert after_plan_resources["account_sellable_shares"] == 0

        run_2 = scene.run(*sell_graph)
        (batch_2,) = scene.call("GET", f"batches?run_id={run_2}")["items"]
        assert scene.call("GET", f"plans?batch_id={batch_2['batch_id']}")["items"] == []
        intent_codes = {i["intent_id"]: i["position"]["security"]["code"] for i in batch_2["intents"]}
        skips_2 = {
            intent_codes[s["intent_id"]]: s for s in scene.call("GET", f"batches/{batch_2['batch_id']}/skips")["items"]
        }
        assert set(skips_2) == {"513050", "159941"}
        assert skips_2["513050"]["blocking_order_id"] is not None
        assert skips_2["159941"]["blocking_order_id"] is not None
