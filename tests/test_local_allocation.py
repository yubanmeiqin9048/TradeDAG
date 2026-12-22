from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event

import pytest

from app.plugin_api import ConfigValue, PluginContext
from app.plugin_api.terminal import AccountEvidence, ActivityEvidence, ReconciliationEvidence, StopSignal
from tests.terminal_fake import OfflinePlugin, fill_fact, position_fact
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
