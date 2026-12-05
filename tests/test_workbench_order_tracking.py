"""
通过正式 HTTP 装配验证未决原单共用账户活动采集。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

from app.terminal_api.context import CommandContext
from app.terminal_api.plugin import AccountEvidence, ActivityEvidence, Clock, ConfigValue
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_journeys import Scene, source, trade


class TrackingScene(Scene):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.activity_reads: list[datetime] = []
        self.asset_reads: list[datetime] = []
        self.activity_fails = False
        self.activity_pause: Event | None = None

        class RecordingPlugin(OfflinePlugin):
            def __init__(plugin, config: dict[str, ConfigValue], clock: Clock) -> None:
                super().__init__(config, clock, control=self.window)

            def activity(plugin, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
                self.activity_reads.append(plugin.clock.now())
                if self.activity_fails:
                    raise TimeoutError
                pause = self.activity_pause
                if pause is not None:
                    assert pause.wait(3)
                return super().activity(start_date, end_date, context)

            def account(plugin, context: CommandContext) -> AccountEvidence:
                self.asset_reads.append(plugin.clock.now())
                return super().account(context)

        self.plugin = RecordingPlugin

    def advance(self, at: datetime) -> None:
        self.clock.at = at
        end = monotonic() + 1.5
        while monotonic() < end:
            row = next(r for r in self.call("GET", "status") if r["service"] == "scheduler")
            if row["checked_at"] and datetime.fromisoformat(row["checked_at"]) == at:
                return
            sleep(0.01)
        raise AssertionError("后台调度未观察到新的时钟")

    def wait_for(self, condition: Callable[[], bool]) -> None:
        end = monotonic() + 1.5
        while monotonic() < end:
            if condition():
                return
            sleep(0.01)
        raise AssertionError("后台未在当前模拟时刻应用终端证据")

    def collection_checked_at(self) -> datetime | None:
        row = next(r for r in self.call("GET", "status") if r["service"] == "reconciliation")
        return datetime.fromisoformat(row["checked_at"]) if row["checked_at"] else None

    def submit_orders(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        unit = self.setup_unit("共享活动采集", 6000)
        run = self.run(*self.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        plans = self.call("GET", f"plans?run_id={run}")["items"]
        self.activity_reads.clear()
        self.asset_reads.clear()
        return [(p, self.call("POST", f"plans/{p['plan_id']}/confirm")) for p in plans]

    def show_orders(self, submitted: list[tuple[dict[str, Any], dict[str, Any]]], status: str) -> None:
        self.window.orders = tuple(
            order_fact(
                p["position"]["security"]["code"],
                "SZ",
                "买入",
                o["external_order_id"],
                "20261120",
                quantity=p["shares"],
                filled=0,
                price=p["limit_price"],
                status=status,
                cancelled=p["shares"] if status == "已撤" else 0,
                amount=0,
            )
            for p, o in submitted
        )


def test_two_orders_share_activity_every_two_seconds_until_reconciled(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        orders = s.submit_orders()
        assert len(orders) == 2
        sent = s.clock.now()
        s.show_orders(orders, "已报")
        s.advance(sent + timedelta(seconds=1.9))
        assert s.activity_reads == []
        s.advance(sent + timedelta(seconds=2))
        s.wait_for(lambda: all(s.call("GET", f"orders/{o['order_id']}")["acceptance"] == "accepted" for _, o in orders))
        s.wait_for(lambda: s.collection_checked_at() == sent + timedelta(seconds=2))
        assert s.activity_reads == [sent + timedelta(seconds=2)]
        assert s.asset_reads == []

        for seconds, count in ((4, 2), (6, 3), (8, 4), (10, 5)):
            s.advance(sent + timedelta(seconds=seconds))
            s.wait_for(
                lambda count=count: len(s.activity_reads) == count and s.collection_checked_at() == s.clock.now()
            )
        assert s.asset_reads == []

        s.show_orders(orders, "已撤")
        s.advance(sent + timedelta(seconds=12))
        s.wait_for(
            lambda: all(s.call("GET", f"orders/{o['order_id']}")["reconciliation"] == "reconciled" for _, o in orders)
        )
        s.wait_for(lambda: s.collection_checked_at() == sent + timedelta(seconds=12))
        s.advance(sent + timedelta(seconds=30))
        assert s.collection_checked_at() == sent + timedelta(seconds=12)
        assert s.activity_reads == [sent + timedelta(seconds=n) for n in (2, 4, 6, 8, 10, 12)]
        assert s.asset_reads == []


def test_failed_activity_backs_off_and_unchanged_success_resets_cadence(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        orders = s.submit_orders()
        sent = s.clock.now()
        s.show_orders(orders, "已报")
        s.activity_fails = True
        for count, (due, early) in enumerate(((2, 5.9), (6, 13.9), (14, 29.9), (30, 45.9)), start=1):
            s.advance(sent + timedelta(seconds=due))
            s.wait_for(lambda count=count: len(s.activity_reads) == count)
            s.wait_for(
                lambda: (
                    next(r for r in s.call("GET", "status") if r["service"] == "reconciliation")["state"] == "limited"
                )
            )
            s.advance(sent + timedelta(seconds=early))
            assert len(s.activity_reads) == count

        s.activity_fails = False
        for due, count in ((46, 5), (48, 6)):
            s.advance(sent + timedelta(seconds=due))
            s.wait_for(
                lambda count=count: len(s.activity_reads) == count and s.collection_checked_at() == s.clock.now()
            )
        assert s.asset_reads == []


def test_lunch_pauses_stable_order_but_cancel_keeps_tracking(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        orders = s.submit_orders()
        s.show_orders(orders, "已报")
        s.advance(s.clock.now() + timedelta(seconds=2))
        s.wait_for(lambda: s.collection_checked_at() == s.clock.now())
        lunchtime = s.clock.now().replace(hour=11, minute=30, second=0, microsecond=0)
        s.advance(lunchtime)
        assert len(s.activity_reads) == 1
        for _, order in orders:
            (reservation,) = s.call("GET", f"reservations?order_id={order['order_id']}")["items"]
            assert reservation["status"] == "active"

        s.advance(lunchtime.replace(hour=13, minute=0))
        s.wait_for(lambda: len(s.activity_reads) == 2 and s.collection_checked_at() == s.clock.now())
        s.advance(lunchtime.replace(hour=14, minute=56, second=59))
        s.wait_for(lambda: len(s.activity_reads) == 3 and s.collection_checked_at() == s.clock.now())
        plan, order = orders[0]
        order_path = f"orders/{order['order_id']}"
        assert s.call("POST", order_path + "/cancel")["cancel_state"] == "requested"
        cancelled_at = s.clock.now()
        close = lunchtime.replace(hour=15, minute=0)
        s.advance(cancelled_at + timedelta(seconds=1.9))
        assert len(s.activity_reads) == 3
        s.advance(close)
        s.wait_for(lambda: len(s.activity_reads) == 4 and s.collection_checked_at() == s.clock.now())
        assert s.call("GET", order_path)["cancel_state"] == "requested"
        s.show_orders([(plan, order)], "已撤")
        s.advance(close + timedelta(seconds=2))
        s.wait_for(lambda: s.call("GET", order_path)["reconciliation"] == "reconciled")
        assert s.asset_reads == []


def test_tracking_attributes_external_fill_once_and_reconciles_assets_from_same_activity(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        orders = s.submit_orders()
        sent = s.clock.now()
        old_basis = s.call("GET", "account/resources")["baseline"]
        s.show_orders(orders, "已报")
        s.window.fills = (
            replace(
                fill_fact(
                    "000001",
                    "SZ",
                    "买入",
                    "manual",
                    "20261120",
                    filled_day="20261120",
                    identity="ext",
                    quantity=100,
                    amount=1000,
                ),
                occurred_at=sent + timedelta(seconds=1),
            ),
        )
        s.window.holdings = (position_fact("000001", "SZ", 100, 0),)
        s.window.available_cash = Decimal(58995)
        s.advance(sent + timedelta(seconds=2))
        s.wait_for(lambda: s.call("GET", "account/external-trades")["total"] == 1)
        resources = s.call("GET", "account/resources")
        assert resources["baseline"] != old_basis
        assert resources["holdings"][0]["shares"] == 100
        assert s.activity_reads == s.asset_reads == [sent + timedelta(seconds=2)]
        s.advance(sent + timedelta(seconds=4))
        s.wait_for(lambda: s.collection_checked_at() == s.clock.now())
        assert s.call("GET", "account/external-trades")["total"] == 1
        assert s.activity_reads == [sent + timedelta(seconds=n) for n in (2, 4)]
        assert s.asset_reads == [sent + timedelta(seconds=2)]


def test_slow_activity_schedules_from_completion_without_queuing(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        orders = s.submit_orders()
        sent = s.clock.now()
        s.show_orders(orders, "已报")
        release = s.activity_pause = Event()
        due = sent + timedelta(seconds=2)
        try:
            s.advance(due)
            s.wait_for(lambda: s.activity_reads == [due])
            s.advance(due + timedelta(seconds=2))
            assert s.activity_reads == [due]
        finally:
            s.activity_pause = None
            release.set()
        finished = s.clock.now()
        s.wait_for(lambda: s.collection_checked_at() == finished)
        s.advance(finished + timedelta(seconds=1.9))
        assert s.activity_reads == [due]
        s.advance(finished + timedelta(seconds=2))
        s.wait_for(lambda: s.activity_reads == [due, s.clock.now()])
        assert s.asset_reads == []


def test_enabled_workflow_and_pending_plans_leave_account_idle(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("只规划", 6000)
        workflow, rev = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        s.asset_reads.clear()
        s.activity_reads.clear()
        run = s.run(workflow, rev)
        assert s.call("GET", f"plans?run_id={run}&status=pending")["total"] == 2
        for seconds in (3, 6, 18):
            s.advance(s.clock.now() + timedelta(seconds=seconds))
        assert s.call("GET", "orders")["total"] == 0
        assert s.activity_reads == s.asset_reads == []
