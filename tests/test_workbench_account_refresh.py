"""
通过官方工作台 HTTP 接口验证主动账户核对。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event

import pytest

from app.terminal_api.context import CommandContext
from app.terminal_api.plugin import ActivityEvidence, CashTransferEvidence, Clock, ConfigValue, ReconciliationEvidence
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_journeys import Scene, source, trade


def test_refresh_books_external_fill_once_and_keeps_plain_reads_saved(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as scene:
        unit = scene.setup_unit("买方", 59000)
        scene.clock.at += timedelta(seconds=1)
        day = scene.clock.now().strftime("%Y%m%d")
        scene.window.fills = (
            replace(
                fill_fact(
                    "000001", "SZ", "买入", "0099", day, filled_day=day, identity="f1", quantity=200, amount=2000
                ),
                occurred_at=scene.clock.now(),
            ),
        )
        scene.window.available_cash = Decimal(57995)
        scene.window.holdings = (position_fact("000001", "SZ", 200, 0),)
        assert scene.call("GET", "account/external-trades")["total"] == 0
        assert scene.call("GET", "account")["holdings"] == []

        first = scene.call("POST", "account/refresh")
        assert first["complete"]
        assert first["snapshot"]["holdings"][0]["shares"] == 200
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 57995
        assert scene.call("GET", "account/unassigned")["holdings"][0]["shares"] == 200
        assert scene.call("GET", "account/external-trades")["total"] == 1

        scene.clock.at += timedelta(seconds=1)
        second = scene.call("POST", "account/refresh")
        assert second["snapshot"]["received_at"] > first["snapshot"]["received_at"]
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 57995
        assert scene.call("GET", "account/external-trades")["total"] == 1


def test_incomplete_activity_keeps_previous_coverage_and_reports_partial_refresh(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    ranges: list[tuple[date, date]] = []

    class IncompletePlugin(OfflinePlugin):
        complete = True

        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
            ranges.append((start_date, end_date))
            return replace(
                super().activity(start_date, end_date, context),
                complete=self.complete,
                reason=None if self.complete else "历史委托缺页",
            )

    scene.plugin = IncompletePlugin
    with scene.open() as workbench:
        baseline_day = workbench.clock.now().date()
        workbench.call("POST", "account/refresh")
        workbench.clock.at += timedelta(days=3)
        IncompletePlugin.complete = False
        partial = workbench.call("POST", "account/refresh")
        assert partial["checks"]["activity"]["reason"] == "历史委托缺页"
        assert partial["checks"]["identity"]["state"] == "verified"
        assert partial["checks"]["cash"]["state"] == "verified"
        assert partial["checks"]["holdings"]["state"] == "verified"
        assert partial["covered_through"] == baseline_day.isoformat()
        assert not partial["complete"]
        assert workbench.call("GET", "account/reconciliation") == partial

        IncompletePlugin.complete = True
        recovered = workbench.call("POST", "account/refresh")
        assert recovered["complete"]
        assert ranges[-2:] == [(baseline_day, workbench.clock.now().date())] * 2


def test_one_refresh_books_local_and_external_fills(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    with scene.open() as workbench:
        unit = workbench.setup_unit("买方", 2005)
        graph = workbench.graph({"input": source("auction_long"), "buy": trade(unit)}, [("input", "buy")])
        workbench.run(*graph)
        (plan,) = workbench.call("GET", "plans")["items"]
        order = workbench.call("POST", f"plans/{plan['plan_id']}/confirm")
        workbench.clock.at += timedelta(seconds=1)
        day = workbench.clock.now().strftime("%Y%m%d")
        local_id = order["external_order_id"]
        workbench.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                local_id,
                day,
                quantity=200,
                filled=200,
                price=10,
                status="已成",
                cancelled=0,
                amount=2000,
            ),
        )
        workbench.window.fills = tuple(
            replace(
                fill_fact(
                    code, "SZ", "买入", contract, day, filled_day=day, identity=contract, quantity=shares, amount=amount
                ),
                occurred_at=workbench.clock.now(),
            )
            for code, contract, shares, amount in (("000002", "0099", 100, 1000), ("000001", local_id, 200, 2000))
        )
        workbench.window.available_cash = Decimal(56990)
        workbench.window.holdings = (position_fact("000001", "SZ", 200, 0), position_fact("000002", "SZ", 100, 0))

        result = workbench.call("POST", "account/refresh")
        assert result["complete"], result
        assert workbench.call("GET", f"orders/{order['order_id']}")["reconciliation"] == "reconciled"
        assert workbench.call("GET", f"orders/{order['order_id']}/fills")["total"] == 1
        assert Decimal(workbench.call("GET", f"units/{unit}")["cash"]) == 0
        assert workbench.call("GET", "positions")["items"][0]["shares"] == 200
        (manual,) = workbench.call("GET", "account/external-trades")["items"]
        assert manual["contract_number"] == "0099"
        assert workbench.call("GET", "account/unassigned")["holdings"][0]["security"]["code"] == "000002"


def test_refresh_credits_only_verified_transfers_to_unassigned_cash(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    transfers: tuple[CashTransferEvidence, ...] = ()

    class TransferPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            return replace(super().reconciliation(start_date, end_date, context), cash_transfers=transfers)

    scene.plugin = TransferPlugin
    with scene.open() as workbench:
        unit = workbench.setup_unit("甲", 50000)
        workbench.clock.at += timedelta(seconds=1)
        workbench.window.available_cash = Decimal(62000)
        unexplained = workbench.call("POST", "account/refresh")
        assert not unexplained["complete"]
        assert "未解释差额" in unexplained["checks"]["cash"]["reason"]
        assert Decimal(workbench.call("GET", "account/unassigned")["cash"]) == 10000
        assert workbench.call("GET", "account/external-trades")["total"] == 0

        transfers = (CashTransferEvidence("test", "bank-001", workbench.clock.now(), Decimal(2000)),)
        for _ in range(2):
            assert workbench.call("POST", "account/refresh")["complete"]
            assert Decimal(workbench.call("GET", "account/unassigned")["cash"]) == 12000
            assert Decimal(workbench.call("GET", f"units/{unit}")["cash"]) == 50000
            assert workbench.call("GET", "account/external-trades")["total"] == 0


def test_concurrent_refreshes_share_one_round_and_page_reads_do_not_collect(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    captured, release, follower_started = Event(), Event(), Event()
    requests: list[tuple[date, date]] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            requests.append((start_date, end_date))
            captured.set()
            assert release.wait(3)
            return super().reconciliation(start_date, end_date, context)

    def follower():
        follower_started.set()
        return scene.call("POST", "account/refresh")

    scene.plugin = CountingPlugin
    with scene.open(), ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(scene.call, "POST", "account/refresh")
        try:
            assert captured.wait(3)
            second = pool.submit(follower)
            assert follower_started.wait(3)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.1)
            assert scene.call("GET", "account/reconciliation") is None
        finally:
            release.set()
        result = first.result(timeout=3)
        assert second.result(timeout=3) == result
        assert result["complete"]
        assert scene.call("GET", "account/reconciliation") == result
        assert scene.call("GET", "account") == result["snapshot"]
        assert len(requests) == 1
        sequential = scene.call("POST", "account/refresh")
        assert sequential["snapshot"]["account_snapshot_id"] != result["snapshot"]["account_snapshot_id"]
        assert len(requests) == 2
