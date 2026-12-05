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
from app.terminal_api.models import SendEvidence, SendStatus
from app.terminal_api.plugin import (
    AccountEvidence,
    ActivityEvidence,
    CashTransferEvidence,
    Clock,
    ConfigValue,
    OrderFreeze,
    OrderRequest,
    ReconciliationEvidence,
)
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_journeys import Scene, source, trade


def test_refresh_persists_resource_basis_and_plain_reads_use_it(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    terminal_reads = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            terminal_reads.append(self.clock.now())
            return super().account(context)

    scene.plugin = CountingPlugin
    with scene.open():
        unit = scene.setup_unit("甲", 50000)
        result = scene.call("POST", "account/refresh")
        snapshot = result["snapshot"]
        reads_after_refresh = len(terminal_reads)
        scene.clock.at += timedelta(seconds=20)
        scene.window.available_cash = Decimal(11)
        projected = scene.call("GET", "account/resources")
        assert projected["baseline"]["account_snapshot_id"] == snapshot["account_snapshot_id"]
        assert projected["baseline"]["snapshot_received_at"] == snapshot["received_at"]
        assert projected["baseline"]["checked_at"] == result["checked_at"]
        assert projected["baseline"]["covered_through"] == result["covered_through"]
        assert Decimal(projected["available_cash"]) == 60000
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 50000
        assert scene.call("GET", "account") == snapshot
    assert len(terminal_reads) == reads_after_refresh
    with scene.open():
        reopened = scene.call("POST", "terminal/connect")
        assert reopened["state"] == "available"
        saved = scene.call("GET", "account/resources")
        assert saved["baseline"] == projected["baseline"] and saved["available_cash"] is None
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 50000


def test_projected_cash_merges_measured_freeze_and_applies_late_fill_and_release_once(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    frozen: tuple[OrderFreeze, ...] = ()

    class FrozenPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            return replace(
                super().account(context), frozen_cash=sum((item.cash for item in frozen), Decimal(0)), freezes=frozen
            )

    scene.plugin = FrozenPlugin
    with scene.open():
        unit = scene.setup_unit("甲", 4000)
        scene.run(*scene.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = scene.call("GET", "plans")["items"]
        assert plan["shares"] == 300
        order = scene.call("POST", f"plans/{plan['plan_id']}/confirm")
        order_path = f"orders/{order['order_id']}"
        scene.clock.at += timedelta(seconds=1)
        day = scene.clock.now().strftime("%Y%m%d")
        contract = order["external_order_id"]
        accepted = order_fact(
            "000001",
            "SZ",
            "买入",
            contract,
            day,
            quantity=300,
            filled=100,
            price=10,
            status="已报",
            cancelled=0,
            amount=990,
        )
        newer_fill = fill_fact(
            "000001", "SZ", "买入", contract, day, filled_day=day, identity="2", quantity=100, amount=990
        )
        older_fill = fill_fact(
            "000001", "SZ", "买入", contract, day, filled_day=day, identity="1", quantity=100, amount=900
        )
        newer_fill = replace(newer_fill, occurred_at=scene.clock.now())
        older_fill = replace(older_fill, occurred_at=scene.clock.now() - timedelta(milliseconds=500))
        scene.window.orders = (accepted,)
        scene.window.fills = (newer_fill,)
        scene.window.available_cash = Decimal(57005)
        scene.window.holdings = (position_fact("000001", "SZ", 100, 0),)
        frozen = (OrderFreeze(accepted, Decimal(2000), 0),)
        refreshed = scene.call("POST", "account/refresh")
        assert refreshed["complete"], refreshed
        basis = scene.call("GET", "account/resources")
        assert Decimal(basis["available_cash"]) == 57005

        scene.clock.at += timedelta(seconds=1)
        scene.window.orders = (replace(accepted, filled_quantity=200, filled_amount=Decimal(1890)),)
        scene.window.fills = (older_fill, newer_fill)
        for _ in range(2):
            assert scene.call("POST", f"{order_path}/query")["filled_shares"] == 200
            projected = scene.call("GET", "account/resources")
            assert projected["baseline"] == basis["baseline"]
            assert Decimal(projected["available_cash"]) == 57105
            assert projected["holdings"] == [
                {"security": {"market": "SZ", "code": "000001"}, "shares": 200, "sellable_shares": 0}
            ]
        assert scene.call("GET", "account") == refreshed["snapshot"]
        assert scene.call("GET", f"{order_path}/fills")["total"] == 2
        scene.call("POST", f"{order_path}/cancel")
        assert scene.call("GET", "account/resources") == projected

        cancelled = order_fact(
            "000001",
            "SZ",
            "买入",
            contract,
            day,
            quantity=300,
            filled=200,
            price=10,
            status="已撤",
            cancelled=100,
            amount=1890,
        )
        scene.window.orders = (cancelled,)
        assert scene.call("POST", f"{order_path}/query")["reconciliation"] == "reconciled"
        released = scene.call("GET", "account/resources")
        assert Decimal(released["available_cash"]) == 58105
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 2105
        assert Decimal(scene.call("GET", "account/unassigned")["cash"]) == 56000

    scene.window.available_cash = Decimal(58105)
    scene.window.holdings = (position_fact("000001", "SZ", 200, 0),)
    frozen = ()
    with scene.open():
        assert scene.call("POST", "account/refresh")["complete"]
        recovered = scene.call("GET", "account/resources")
        assert recovered["holdings"] == released["holdings"]
        assert Decimal(recovered["available_cash"]) == Decimal(released["available_cash"])
        assert recovered["issues"] == []


def test_projection_limits_cash_and_security_failures_to_their_evidence(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (position_fact("000001", "SZ", 200, 200), position_fact("000002", "SZ", 300, 300))
    cash_known = True

    class PartialPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            evidence = super().account(context)
            return evidence if cash_known else replace(evidence, available_cash=None, frozen_cash=None)

    scene.plugin = PartialPlugin
    with scene.open():
        assert scene.call("POST", "account/refresh")["complete"]
        original = scene.call("GET", "account/resources")
        cash_known = False
        failed = scene.call("POST", "account/refresh")
        assert failed["snapshot"]["available_cash"] is None
        cash_missing = scene.call("GET", "account/resources")
        assert cash_missing["available_cash"] is None
        assert cash_missing["holdings"] == original["holdings"]
        assert [i["scope"] for i in cash_missing["issues"]] == ["cash"]

        cash_known = True
        scene.window.holdings = (position_fact("000001", "SZ", 100, 100), position_fact("000002", "SZ", 300, 300))
        failed = scene.call("POST", "account/refresh")
        assert not failed["complete"]
        local_mismatch = scene.call("GET", "account/resources")
        assert Decimal(local_mismatch["available_cash"]) == 60000
        assert local_mismatch["holdings"] == [
            {"security": {"market": "SZ", "code": "000001"}, "shares": None, "sellable_shares": None},
            original["holdings"][1],
        ]
        assert [(i["scope"], i["security"]["code"]) for i in local_mismatch["issues"]] == [("security", "000001")]


def test_full_refresh_crossing_a_committed_fill_preserves_projection_then_rebases(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    blocked = False
    captured, release = Event(), Event()

    class ConcurrentPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            evidence = super().reconciliation(start_date, end_date, context)
            if blocked:
                captured.set()
                assert release.wait(5)
            return evidence

    scene.plugin = ConcurrentPlugin
    with scene.open(), ThreadPoolExecutor(max_workers=1) as pool:
        unit = scene.setup_unit("甲", 2005)
        scene.run(*scene.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = scene.call("GET", "plans")["items"]
        order = scene.call("POST", f"plans/{plan['plan_id']}/confirm")
        order_id = order["order_id"]
        scene.clock.at += timedelta(seconds=1)
        at = scene.clock.now()
        day = at.date().isoformat()
        old = scene.call("GET", "account/resources")
        blocked = True
        pending = pool.submit(scene.call, "POST", "account/refresh")
        try:
            assert captured.wait(5)
            scene.call(
                "POST",
                f"orders/{order_id}/evidence",
                {
                    "evidence_id": "final-fill",
                    "order_id": order_id,
                    "external_order_id": order["external_order_id"],
                    "observed_at": at.isoformat(),
                    "trading_date": day,
                    "source_reference": "完整成交回报",
                    "fact": "filled",
                    "cumulative_shares": 200,
                    "cancelled_shares": 0,
                    "cumulative_amount": "1900",
                    "fills": [
                        {
                            "fill_id": "1",
                            "order_id": order_id,
                            "external_order_id": order["external_order_id"],
                            "trading_date": day,
                            "shares": 200,
                            "amount": "1900",
                        }
                    ],
                },
            )
        finally:
            release.set()
        assert not pending.result(timeout=5)["complete"]
        current = scene.call("GET", "account/resources")
        assert current["baseline"] == old["baseline"]
        assert current["issues"] == []
        assert Decimal(current["available_cash"]) == 58095
        assert current["holdings"][0]["shares"] == 200
        assert Decimal(scene.call("GET", f"units/{unit}")["cash"]) == 100

        blocked = False
        scene.clock.at += timedelta(seconds=1)
        scene.window.available_cash = Decimal(58095)
        scene.window.holdings = (position_fact("000001", "SZ", 200, 0),)
        assert scene.call("POST", "account/refresh")["complete"]
        replaced = scene.call("GET", "account/resources")
        assert replaced["baseline"] != old["baseline"]
        assert replaced["holdings"] == current["holdings"]
        assert Decimal(replaced["available_cash"]) == 58095


def test_unknown_sell_keeps_its_reservation_and_identity_in_restored_projection(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    restored = tmp_path / "restored"
    scene.window.holdings = (position_fact("000001", "SZ", 300, 300),)

    class UnknownSendPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=scene.window)

        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            self.control.send(request, context)
            return SendEvidence(SendStatus.UNKNOWN, None, "结果未知")

    scene.plugin = UnknownSendPlugin
    with scene.open():
        unit = scene.setup_unit(
            "甲",
            0,
            (
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 200,
                    "amount": 2000,
                    "fee": 5,
                    "bought": "2026-11-19",
                },
            ),
        )
        scene.run(*scene.graph({"p": {"kind": "positions", "unit_ids": [unit]}, "s": trade()}, [("p", "s")]))
        (plan,) = scene.call("GET", "plans")["items"]
        order = scene.call("POST", f"plans/{plan['plan_id']}/confirm")
        assert order["send_state"] == "possibly_sent" and order["external_order_id"] is None
        scene.clock.at += timedelta(seconds=1)
        assert scene.call("POST", "account/refresh")["complete"]
        projected = scene.call("GET", "account/resources")
        assert projected["holdings"][0]["sellable_shares"] == 100
        assert scene.call("GET", "positions")["items"][0]["sellable_shares"] == 0
        backup = scene.call("POST", "backups")["backup_id"]
        scene.call("POST", f"backups/{backup}/restore", {"directory": str(restored)})

    for directory in (scene.path, restored):
        with scene.open(directory, plugin_available=False):
            assert scene.call("GET", "terminal")["state"] == "limited"
            assert scene.call("GET", f"orders/{order['order_id']}")["external_order_id"] is None
            (held,) = scene.call("GET", f"reservations?order_id={order['order_id']}")["items"]
            assert held["status"] == "active" and held["shares"] == 200
        with scene.open(directory):
            assert scene.call("POST", "terminal/connect")["state"] == "available"
            assert scene.call("POST", "account/refresh")["complete"]
            recovered = scene.call("GET", "account/resources")
            assert recovered["baseline"]["covered_through"] == projected["baseline"]["covered_through"]
            assert recovered["holdings"] == projected["holdings"]
            current = scene.call("GET", f"orders/{order['order_id']}")
            assert (
                current["order_id"],
                current["send_state"],
                current["external_order_id"],
                current["reconciliation"],
            ) == (order["order_id"], "possibly_sent", None, order["reconciliation"])
            (reservation,) = scene.call("GET", f"reservations?order_id={order['order_id']}")["items"]
            assert reservation["status"] == "active" and reservation["shares"] == 200
    assert len(scene.window.commands) == 1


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
