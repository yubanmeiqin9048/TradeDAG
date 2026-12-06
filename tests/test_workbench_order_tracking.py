"""
通过正式 HTTP 装配验证未决原单共用账户活动采集。
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any, cast

import httpx2

from app.terminal_api.context import CommandContext
from app.terminal_api.models import ExternalOrderReference, FillEvidence, OrderStatus, SendEvidence
from app.terminal_api.plugin import (
    AccountEvidence,
    ActivityEvidence,
    Clock,
    ConfigValue,
    OrderFreeze,
    OrderRequest,
    QueryEvidence,
)
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_journeys import Scene, source, trade


class TrackingScene(Scene):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.activity_reads: list[datetime] = []
        self.activity_ranges: list[tuple[date, date]] = []
        self.asset_reads: list[datetime] = []
        self.activity_fails = False
        self.activity_pause: Event | None = None
        self.history_missing = False
        self.independent_current = False
        self.assets_missing = False
        self.freezes: tuple[OrderFreeze, ...] = ()

        class RecordingPlugin(OfflinePlugin):
            def __init__(plugin, config: dict[str, ConfigValue], clock: Clock) -> None:
                super().__init__(config, clock, control=self.window)

            def activity(plugin, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
                self.activity_reads.append(plugin.clock.now())
                self.activity_ranges.append((start_date, end_date))
                if self.activity_fails:
                    raise TimeoutError
                pause = self.activity_pause
                if pause is not None:
                    assert pause.wait(3)
                evidence = super().activity(start_date, end_date, context)
                if self.history_missing:
                    current = None
                    if self.independent_current and start_date < end_date:
                        current = replace(
                            evidence,
                            start_date=end_date,
                            orders=tuple(o for o in evidence.orders if o.reference.order_date == end_date),
                            fills=tuple(f for f in evidence.fills if f.fill_date == end_date),
                        )
                    return replace(evidence, complete=False, reason="历史委托缺页", current=current)
                return evidence

            def account(plugin, context: CommandContext) -> AccountEvidence:
                self.asset_reads.append(plugin.clock.now())
                if self.assets_missing:
                    raise TimeoutError
                return replace(
                    super().account(context),
                    frozen_cash=sum((freeze.cash for freeze in self.freezes), Decimal(0)),
                    freezes=self.freezes,
                )

        self.plugin = RecordingPlugin

    def advance(self, at: datetime) -> None:
        self.clock.at = at
        self.wake_scheduler()
        end = monotonic() + 1.5
        while monotonic() < end:
            row = next(r for r in self.call("GET", "status") if r["service"] == "scheduler")
            if row["checked_at"] and datetime.fromisoformat(row["checked_at"]) == at:
                return
            self.wake_scheduler()
            sleep(0.005)
        raise AssertionError("后台调度未观察到新的时钟")

    def wait_for(self, condition: Callable[[], bool], *, timeout: float = 1.5) -> None:
        end = monotonic() + timeout
        while monotonic() < end:
            if condition():
                return
            sleep(0.005)
        raise AssertionError("后台未在当前模拟时刻应用终端证据")

    def collection_checked_at(self) -> datetime | None:
        row = next(r for r in self.call("GET", "status") if r["service"] == "reconciliation")
        return datetime.fromisoformat(row["checked_at"]) if row["checked_at"] else None

    def submit_orders(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        unit = self.setup_unit("共享活动采集", 6000)
        run = self.run(*self.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        plans = self.plans_for(run)
        self.activity_reads.clear()
        self.asset_reads.clear()
        return [(p, self.call("POST", f"plans/{p['plan_id']}/confirm")) for p in plans]

    def plans_for(self, run_id: str) -> list[dict[str, Any]]:
        (batch,) = self.call("GET", f"batches?run_id={run_id}")["items"]
        return self.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]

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


def test_manual_history_query_does_not_refresh_account_or_save_failed_observations(tmp_path: Path, monkeypatch) -> None:
    scene = TrackingScene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    references: list[ExternalOrderReference] = []
    outcome = "match"
    original_query = scene.plugin.query

    def query(plugin: OfflinePlugin, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        references.append(reference)
        if outcome == "missing":
            return QueryEvidence(not_found=True)
        if outcome == "timeout":
            raise TimeoutError("不应回显的原生错误")
        result = original_query(plugin, reference, context)
        if outcome == "wrong_price" and result.order is not None:
            return replace(result, order=replace(result.order, limit_price=Decimal(9)))
        return result

    monkeypatch.setattr(scene.plugin, "query", query)
    with scene.open() as s:
        submitted = s.submit_orders()
        ((plan, order),) = submitted
        s.show_orders(submitted, "已撤")
        path = f"orders/{order['order_id']}"
        assert s.call("POST", path + "/query")["reconciliation"] == "reconciled"
        s.advance(s.clock.now() + timedelta(days=1))
        saved = s.call("GET", path + "/evidence")["items"]
        reconciled = s.call("GET", path)
        assert saved[-1]["fact"] == "remainder_cancelled"
        headers = {"Idempotency-Key": "manual-history"}
        for outcome, status, message in (
            ("timeout", 503, "本次未能核实"),
            ("missing", 422, "历史表未找到匹配委托"),
            ("wrong_price", 422, "与原单身份或原计划不一致"),
            ("conflict", 422, "与已核对结果冲突"),
        ):
            if outcome == "conflict":
                original = s.window.orders[0]
                assert original.cancelled_quantity == plan["shares"]
                s.window.orders = (
                    replace(
                        original,
                        filled_quantity=plan["shares"],
                        filled_amount=None,
                        cancelled_quantity=0,
                        status=OrderStatus.FILLED,
                    ),
                )
            response = s.http.post(path + "/query", headers=headers)
            assert response.status_code == status
            assert message in response.json()["message"] and "本次未更新原单" in response.json()["message"]
            assert s.call("GET", path) == reconciled
            assert s.call("GET", path + "/evidence")["items"] == saved
        outcome = "match"
        s.show_orders(submitted, "已撤")
        assert s.http.post(path + "/query", headers=headers).json() == reconciled
        assert s.http.post(path + "/query", headers=headers).json() == reconciled
        assert references == [ExternalOrderReference("test", date(2026, 11, 20), order["external_order_id"])] * 6
        assert s.activity_reads == s.asset_reads == []
        assert len(s.window.commands) == 1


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
        assert s.activity_reads == [sent + timedelta(seconds=2)] * 2
        assert s.asset_reads == [sent + timedelta(seconds=2)]
        s.advance(sent + timedelta(seconds=4))
        s.wait_for(lambda: s.collection_checked_at() == s.clock.now())
        assert s.call("GET", "account/external-trades")["total"] == 1
        assert s.activity_reads == [
            sent + timedelta(seconds=2),
            sent + timedelta(seconds=2),
            sent + timedelta(seconds=4),
        ]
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


def test_first_tracking_interval_uses_native_dispatch_when_echo_is_slow(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    waiting, release = Event(), Event()

    class SlowEchoPlugin(cast(Any, scene.plugin)):
        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            result = super().send(request, context)
            waiting.set()
            assert release.wait(3)
            return result

    scene.plugin = SlowEchoPlugin
    with scene.open() as s, ThreadPoolExecutor(1) as pool:
        unit = s.setup_unit("慢回显", 3000)
        run = s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = s.plans_for(run)
        s.activity_reads.clear()
        sending = pool.submit(s.call, "POST", f"plans/{plan['plan_id']}/confirm")
        try:
            assert waiting.wait(2)
            due = s.clock.now() + timedelta(seconds=2)
            s.advance(due)
            assert s.activity_reads == []
        finally:
            release.set()
        sending.result(timeout=2)
        s.wait_for(lambda: s.activity_reads == [due])


def test_history_gap_still_reconciles_precisely_matched_current_order(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    scene.auction_codes = ["000001"]

    def source_today(request: httpx2.Request) -> httpx2.Response:
        data = Scene.source(scene, request).json()
        data["data"]["trading_date"] = request.url.params["date"]
        return httpx2.Response(200, json=data)

    scene.source = source_today

    class DailyContractPlugin(cast(Any, scene.plugin)):
        def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
            proof = super().send(request, context)
            return replace(proof, reference=ExternalOrderReference(self.account_id, request.order_date, "0001"))

    scene.plugin = DailyContractPlugin
    with scene.open() as s:
        [(_, older)] = s.submit_orders()
        scene.clock.at += timedelta(days=3)
        assert s.call("POST", "account/refresh")["complete"]
        unit = s.setup_unit("同合同号当日原单", 3000)
        scene.auction_codes = ["000002"]
        run = s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = s.plans_for(run)
        original = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        assert original["external_order_id"] == older["external_order_id"]
        scene.history_missing = scene.independent_current = True
        scene.window.orders = (
            order_fact(
                "000002",
                "SZ",
                "买入",
                original["external_order_id"],
                "20261123",
                quantity=plan["shares"],
                filled=0,
                price=plan["limit_price"],
                status="已撤",
                cancelled=plan["shares"],
                amount=0,
            ),
        )
        result = s.call("POST", "account/refresh")
        assert not result["complete"]
        assert result["covered_through"] == "2026-11-23" and result["checks"]["activity"]["state"] == "failed"
        assert s.call("GET", f"orders/{original['order_id']}")["termination"] == "remainder_cancelled"
        assert s.call("GET", f"orders/{older['order_id']}")["reconciliation"] != "reconciled"
        assert s.call("GET", "account/external-trades")["total"] == 0


def test_enabled_workflow_and_pending_plans_leave_account_idle(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("只规划", 6000)
        workflow, rev = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        s.asset_reads.clear()
        s.activity_reads.clear()
        run = s.run(workflow, rev)
        assert [p["status"] for p in s.plans_for(run)] == ["pending", "pending"]
        for seconds in (3, 6, 18):
            s.advance(s.clock.now() + timedelta(seconds=seconds))
        assert s.call("GET", "orders")["total"] == 0
        assert s.activity_reads == s.asset_reads == []


def test_recovery_tracks_original_before_full_basis_without_losing_overlap(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    with scene.open() as s:
        first, second = s.submit_orders()
        plan, order = first
        s.show_orders([first, second], "已报")
        s.call("POST", f"orders/{order['order_id']}/cancel")
    friday = scene.clock.now().date()
    scene.clock.at += timedelta(days=3)
    monday = scene.clock.now().date()
    scene.assets_missing = True
    scene.activity_ranges.clear()
    with scene.open() as s:
        assert not s.call("POST", "account/refresh")["complete"]
        assert s.call("GET", f"orders/{second[1]['order_id']}")["acceptance"] == "accepted"
        pending = s.call("GET", f"orders/{order['order_id']}")
        assert pending["cancel_state"] == "requested"
        (reservation,) = s.call("GET", f"reservations?order_id={order['order_id']}")["items"]
        assert reservation["status"] == "active" and Decimal(reservation["cash"]) == 2005

        s.show_orders([first, second], "已撤")
        s.advance(s.clock.now() + timedelta(seconds=2))
        s.wait_for(lambda: s.call("GET", f"orders/{second[1]['order_id']}")["reconciliation"] == "reconciled")
        s.wait_for(
            lambda: s.call("GET", f"reservations?order_id={order['order_id']}")["items"][0]["status"] == "released"
        )
        assert len(s.activity_ranges) >= 2 and set(s.activity_ranges) == {(friday, monday)}
        # 原单已经由活动跟踪终结；启动资产失败的区间仍要从星期五重叠补齐。
        scene.assets_missing = False
        recovered = s.call("POST", "account/refresh")
        assert recovered["complete"] and recovered["covered_through"] == monday.isoformat()
        assert s.activity_ranges[-1] == (friday, monday)
        assert s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"] == order["order_id"]
    assert len(scene.window.commands) == 3


def test_workbench_reconciles_trades_and_attribution_after_restart_and_backup(tmp_path: Path) -> None:
    scene = TrackingScene(tmp_path / "live")
    restored = tmp_path / "restored"
    friday = scene.clock.now().date()
    monday = friday + timedelta(days=3)
    with scene.open() as s:
        s.wait_for(lambda: bool((result := s.call("GET", "account/reconciliation")) and result["complete"]), timeout=8)
        assert s.activity_ranges == [(friday, friday)] and len(s.asset_reads) == 1
        unit = s.setup_unit("连续买入", 6000)
        recipient = s.call("POST", "units", {"name": "归属", "max_holdings": 2, "allocation": "equal_batch"})["unit_id"]
        initial_basis = s.call("GET", "account/resources")["baseline"]
        workflow, rev = s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")])
        s.asset_reads.clear()
        s.activity_reads.clear()
        s.advance(s.clock.now() + timedelta(seconds=30))
        run = s.run(workflow, rev)
        first, second = sorted(s.plans_for(run), key=lambda p: p["position"]["security"]["code"])
        assert [(p["shares"], Decimal(p["limit_price"])) for p in (first, second)] == [(200, 10), (200, 10)]
        assert Decimal(s.call("GET", f"plans/{first['plan_id']}/resources")["account_available_cash"]) == 60000
        original, finished = (s.call("POST", f"plans/{p['plan_id']}/confirm") for p in (first, second))
        sent = s.clock.now()
        original_path = f"orders/{original['order_id']}"
        assert s.activity_reads == s.asset_reads == []
        assert s.window.commands == ["buy 000001 10.00 200 -notip", "buy 000002 10.00 200 -notip"]

        def buy_fill(code: str, contract: str, identity: str, shares: int) -> FillEvidence:
            return replace(
                fill_fact(
                    code,
                    "SZ",
                    "买入",
                    contract,
                    "20261120",
                    filled_day="20261120",
                    identity=identity,
                    quantity=shares,
                    amount=shares * 10,
                ),
                occurred_at=scene.clock.now(),
            )

        partial = order_fact(
            "000001",
            "SZ",
            "买入",
            original["external_order_id"],
            "20261120",
            quantity=200,
            filled=100,
            price=10,
            status="已报",
            cancelled=0,
            amount=1000,
        )
        full = order_fact(
            "000002",
            "SZ",
            "买入",
            finished["external_order_id"],
            "20261120",
            quantity=200,
            filled=200,
            price=10,
            status="已成",
            cancelled=0,
            amount=2000,
        )
        local_fills = (
            buy_fill("000001", partial.reference.contract_number, "a", 100),
            buy_fill("000002", full.reference.contract_number, "b", 200),
        )
        s.window.orders = (partial, full)
        s.window.fills = local_fills
        s.window.available_cash = Decimal(55990)
        s.window.holdings = (position_fact("000001", "SZ", 100, 0), position_fact("000002", "SZ", 200, 0))
        s.freezes = (OrderFreeze(partial, Decimal(1000), 0),)
        s.advance(sent + timedelta(seconds=1.9))
        assert s.activity_reads == []
        s.advance(sent + timedelta(seconds=2))
        s.wait_for(lambda: s.collection_checked_at() == s.clock.now())
        assert s.activity_reads == [s.clock.now()] and s.asset_reads == []
        assert s.call("GET", original_path)["filled_shares"] == 100
        projected = s.call("GET", "account/resources")
        assert projected["baseline"] == initial_basis and Decimal(projected["available_cash"]) == 55990
        assert s.call("POST", original_path + "/cancel")["cancel_state"] == "requested"

        s.clock.at += timedelta(seconds=1)
        manual = buy_fill("000002", "manual", "c", 100)
        s.window.fills += (manual,)
        s.window.available_cash = Decimal(54985)
        s.window.holdings = (position_fact("000001", "SZ", 100, 0), position_fact("000002", "SZ", 300, 0))
        refreshed = s.call("POST", "account/refresh")
        assert refreshed["complete"] and s.activity_reads[-1:] == s.asset_reads == [s.clock.now()]
        (external,) = s.call("GET", "account/external-trades")["items"]
        assert s.call("GET", "account/unassigned")["holdings"][0]["shares"] == 100
        allocation = s.call(
            "POST",
            "allocations",
            {
                "unit_id": recipient,
                "cash": 500,
                "account_snapshot_id": refreshed["snapshot"]["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "000002"},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 5,
                        "bought": friday.isoformat(),
                    }
                ],
            },
        )
        assert len(s.activity_reads) == 2 and len(s.asset_reads) == 1
        confirmed = s.call("POST", f"allocations/{allocation['allocation_id']}/confirm")
        assert confirmed["status"] == "confirmed"
        assert len(s.activity_reads) == 3 and len(s.asset_reads) == 2
        (reservation,) = s.call("GET", f"reservations?order_id={original['order_id']}")["items"]
        assert reservation["status"] == "active" and Decimal(reservation["cash"]) == 1000
        saved = s.call("GET", "account/resources")
        assert saved["baseline"]["covered_through"] == friday.isoformat()
        backup = s.call("POST", "backups")["backup_id"]
        assert s.call("POST", f"backups/{backup}/verify")["backup_id"] == backup
        assert s.call("POST", f"backups/{backup}/restore", {"directory": str(restored)})["backup_id"] == backup

    scene.clock.at += timedelta(seconds=10)
    later = buy_fill("000002", "manual", "d", 100)
    scene.clock.at += timedelta(days=3)
    scene.window.fills = (later, *local_fills, manual)
    scene.window.available_cash = Decimal(53985)
    scene.window.holdings = (position_fact("000001", "SZ", 100, 100), position_fact("000002", "SZ", 400, 400))

    for directory in (scene.path, restored):
        scene.activity_ranges.clear()
        scene.asset_reads.clear()
        scene.history_missing = directory == restored
        with scene.open(directory) as s:
            if scene.history_missing:
                s.wait_for(
                    lambda: s.call("GET", "account/reconciliation")["checks"]["activity"]["reason"] == "历史委托缺页",
                    timeout=5,
                )
                gap = s.call("GET", "account/reconciliation")
                assert gap["covered_through"] == friday.isoformat()
                blocked = s.call("GET", "account/resources")
                assert blocked["baseline"] == saved["baseline"]
                assert blocked["issues"][0]["reason"] == "历史委托缺页"
                assert s.call("GET", "account/external-trades")["items"] == [external]
                scene.history_missing = False
                scene.window.fills = (later, *local_fills, replace(manual, amount=Decimal(1010)))
                conflict = s.call("POST", "account/refresh")
                assert not conflict["complete"] and conflict["covered_through"] == friday.isoformat()
                assert conflict["checks"]["activity"]["reason"] == "历史成交身份出现矛盾事实"
                assert s.call("GET", "account/external-trades")["items"] == [external]
                scene.window.fills = (later, *local_fills, manual)
                assert s.call("POST", "account/refresh")["complete"]
            else:
                s.wait_for(
                    lambda: s.call("GET", "account/reconciliation")["covered_through"] == monday.isoformat(), timeout=5
                )
                assert scene.activity_ranges == [(friday, monday)] and len(scene.asset_reads) == 1
            assert scene.activity_ranges[0] == (friday, monday)
            recovered = s.call("GET", "account/resources")
            assert recovered["baseline"]["covered_through"] == monday.isoformat()
            assert Decimal(recovered["available_cash"]) == 53985 and not recovered["issues"]
            pending = s.call("GET", original_path)
            assert (pending["external_order_id"], pending["filled_shares"], pending["cancel_state"]) == (
                original["external_order_id"],
                100,
                "requested",
            )
            assert Decimal(pending["calculated_fee"]) == 5
            assert s.call("GET", f"reservations?order_id={original['order_id']}")["items"] == [reservation]
            assert s.call("GET", f"{original_path}/fills")["total"] == 1
            assert s.call("GET", f"orders/{finished['order_id']}/fills")["total"] == 1
            assert Decimal(s.call("GET", f"units/{unit}")["cash"]) == 2990
            assert Decimal(s.call("GET", f"units/{recipient}")["cash"]) == 500
            assert [
                (p["shares"], p["sellable_shares"]) for p in s.call("GET", f"positions?unit_id={recipient}")["items"]
            ] == [(100, 100)]
            external_trades = s.call("GET", "account/external-trades")
            assert external_trades["total"] == 2 and external in external_trades["items"]
            assert s.call("GET", "account/unassigned")["holdings"][0]["shares"] == 100
            assert s.call("POST", "account/refresh")["complete"]
            assert s.call("GET", "account/external-trades")["items"] == external_trades["items"]
            assert s.call("POST", f"plans/{first['plan_id']}/confirm")["order_id"] == original["order_id"]
            if directory == restored:
                reads = len(s.activity_reads), len(s.asset_reads)
                sell_run = s.run(
                    *s.graph({"p": {"kind": "positions", "unit_ids": [recipient]}, "s": trade()}, [("p", "s")])
                )
                (sell_plan,) = s.plans_for(sell_run)
                assert sell_plan["shares"] == 100
                sent_order = s.call("POST", f"plans/{sell_plan['plan_id']}/confirm")
                assert sent_order["external_order_id"] == "0004"
                assert (len(s.activity_reads), len(s.asset_reads)) == reads
    assert scene.window.commands == [
        "buy 000001 10.00 200 -notip",
        "buy 000002 10.00 200 -notip",
        "cancel -h 0001",
        "sell 000002 10.00 100 -notip",
    ]
