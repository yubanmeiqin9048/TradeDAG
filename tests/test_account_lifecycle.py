"""
通过正式工作台 HTTP 装配验证账户核对的生命周期与准入。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

from app.plugin_api import ConfigValue, PluginContext
from app.plugin_api.terminal import (
    ActivityEvidence,
    CommandContext,
    Exchange,
    ExternalOrderReference,
    FillEvidence,
    ReconciliationEvidence,
    Security,
    Side,
)
from tests.terminal_fake import OfflinePlugin, order_fact, position_fact
from tests.test_trading_journeys import Scene, source, trade


def _reconciliation(scene: Scene, day: str) -> dict[str, Any]:
    end = monotonic() + 8
    while monotonic() < end:
        result = scene.call("GET", "account/reconciliation")
        if result and result["covered_through"] == day and result["complete"]:
            return result
        sleep(0.01)
    raise AssertionError(f"未完成 {day} 的账户核对：{scene.call('GET', 'account/reconciliation')}")


def test_idle_startup_completes_account_reconciliation_after_nine(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    at = datetime.fromisoformat("2026-11-20T11:00:00+08:00")
    assert at.tzinfo is not None
    scene.clock.at = at
    started = Event()

    class RecordingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            started.set()
            return super().reconciliation(start_date, end_date, context)

    scene.plugin = RecordingPlugin
    with scene.open() as s:
        assert started.wait(1), "空闲工作台启动应立即请求完整核对"
        _reconciliation(s, "2026-11-20")


def test_each_reconnect_reconciles_and_daily_uses_beijing_calendar(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    at = datetime.fromisoformat("2026-11-20T00:59:00+00:00")
    assert at.tzinfo is not None
    scene.clock.at = at
    rounds: list[tuple[str, str]] = []

    class RecordingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            rounds.append((start_date.isoformat(), end_date.isoformat()))
            return super().reconciliation(start_date, end_date, context)

    def advance(s: Scene, at: str) -> None:
        parsed = datetime.fromisoformat(at)
        assert parsed.tzinfo is not None
        scene.clock.at = parsed
        s.wake_scheduler()
        end = monotonic() + 2
        while monotonic() < end:
            row = next(r for r in s.call("GET", "status") if r["service"] == "scheduler")
            if row["checked_at"] and datetime.fromisoformat(row["checked_at"]) == scene.clock.at:
                return
            s.wake_scheduler()
            sleep(0.005)
        raise AssertionError("后台调度未观察到新的时钟")

    scene.plugin = RecordingPlugin
    with scene.open() as s:
        initial = _reconciliation(s, "2026-11-20")
        advance(s, "2026-11-20T01:00:00+00:00")
        assert s.call("GET", "account/reconciliation") == initial
        for _ in range(2):
            s.call("POST", "terminal/connect")
            result = _reconciliation(s, "2026-11-20")
            assert result["snapshot"]["account_snapshot_id"] != initial["snapshot"]["account_snapshot_id"]
            initial = result
        advance(s, "2026-11-21T01:00:00+00:00")
        assert s.call("GET", "account/reconciliation") == initial
        advance(s, "2026-11-23T00:59:59+00:00")
        assert s.call("GET", "account/reconciliation") == initial
        advance(s, "2026-11-23T01:00:00+00:00")
        _reconciliation(s, "2026-11-23")
        assert rounds == [("2026-11-20", "2026-11-20")] * 3 + [("2026-11-20", "2026-11-23")]


def test_cross_day_failed_full_round_keeps_fixed_plan_until_recovery(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    available = True

    class IntermittentPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            result = super().reconciliation(start_date, end_date, context)
            return result if available else replace(result, account=None)

    scene.plugin = IntermittentPlugin
    with scene.open() as s:
        _reconciliation(s, "2026-11-20")
        unit = s.setup_unit("跨日恢复", 6000)
        graph = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        available = False
        scene.clock.at += timedelta(days=3)
        run = s.run(*graph, wait=False)
        s.wait_run(run, advance_clock=False)
        (pending,) = s.call("GET", f"plans?run_id={run}")["items"]
        path = f"plans/{pending['plan_id']}"
        before = s.call("GET", path + "/resources")
        assert before["account_baseline"]["covered_through"] == "2026-11-20"
        assert before["account_available_cash"] is None
        assert s.http.post(path + "/confirm", headers={"Idempotency-Key": "await-basis"}).status_code == 503
        held = s.call("GET", path)
        assert held["status"] == "authorized" and held["deadline"] == pending["deadline"]
        assert s.call("GET", f"units/{unit}")["cash"] == "6000"
        assert s.call("GET", "orders")["total"] == 0 and scene.window.commands == []

        s.wake_scheduler()
        end = monotonic() + 2
        while monotonic() < end:
            failed = s.call("GET", "account/reconciliation")
            status = next(row for row in s.call("GET", "status") if row["service"] == "reconciliation")
            if (
                not failed["complete"]
                and failed["checks"]["cash"]["state"] == "failed"
                and datetime.fromisoformat(failed["checked_at"]) == scene.clock.now()
                and status["state"] == "limited"
                and status["checked_at"] == failed["checked_at"]
            ):
                break
            s.wake_scheduler()
            sleep(0.005)
        else:
            raise AssertionError("跨日核对失败未落盘")
        # 后台状态在本轮完成后更新，此时下次核对时间已经登记。
        failed_at = datetime.fromisoformat(failed["checked_at"])
        assert failed_at.tzinfo is not None
        available = True
        scene.clock.at = failed_at + timedelta(seconds=6)
        s.wake_scheduler()
        _reconciliation(s, "2026-11-23")
        end = monotonic() + 2
        while monotonic() < end:
            orders = s.call("GET", "orders")["items"]
            if orders and orders[0]["external_order_id"]:
                (order,) = orders
                break
            sleep(0.005)
        else:
            raise AssertionError("经核对恢复的固定计划未由后台提交")
        assert order["plan_id"] == pending["plan_id"] and len(scene.window.commands) == 1


def test_reconnect_after_capture_started_requires_new_round_and_blocks_admission(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    block_refresh, found_old, release_old, found_new, release_new = (Event() for _ in range(5))

    class PausedPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            if block_refresh.is_set():
                block_refresh.clear()
                found_old.set()
                assert release_old.wait(3)
            elif found_old.is_set() and not found_new.is_set():
                found_new.set()
                assert release_new.wait(3)
            return super().reconciliation(start_date, end_date, context)

    scene.plugin = PausedPlugin
    with scene.open() as s, ThreadPoolExecutor(max_workers=2) as pool:
        initial = _reconciliation(s, "2026-11-20")
        unit = s.setup_unit("重连准入", 6000)
        run = s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = s.call("GET", f"plans?run_id={run}")["items"]
        path = f"plans/{plan['plan_id']}/confirm"
        assets = s.call("GET", "account/unassigned")
        preview = s.call(
            "POST",
            "allocations",
            {"unit_id": unit, "cash": "100", "account_snapshot_id": assets["account_snapshot_id"], "lots": []},
        )
        allocation_path = f"allocations/{preview['allocation_id']}/confirm"
        block_refresh.set()
        allocation = pool.submit(s.http.post, allocation_path)
        try:
            assert found_old.wait(2)
            reconnect = pool.submit(s.call, "POST", "terminal/connect")
            deadline = monotonic() + 2
            while monotonic() < deadline:
                status = next(r for r in s.call("GET", "status") if r["service"] == "reconciliation")
                if status["state"] == "limited" and "重连" in (status["reason"] or ""):
                    break
                sleep(0.01)
            else:
                raise AssertionError("工作台未登记新的连接核对需求")
            release_old.set()
            assert found_new.wait(2)
            delayed = allocation.result(timeout=2)
            assert delayed.status_code == 503 and "重连" in delayed.json()["message"]
            assert s.call("GET", f"units/{unit}")["cash"] == "6000"
            refused = s.http.post(path, headers={"Idempotency-Key": "reconnect-blocked"})
            assert refused.status_code == 503 and "重连" in refused.json()["message"]
            assert scene.window.commands == []
        finally:
            release_old.set()
            release_new.set()
        assert reconnect.result()["state"] == "available"
        assert _reconciliation(s, "2026-11-20")["snapshot"] != initial["snapshot"]
        assert s.call("POST", allocation_path)["status"] == "confirmed"
        assert s.call("POST", path)["plan_id"] == plan["plan_id"]
        assert len(scene.window.commands) == 1


def test_reconnect_rejects_fill_from_obsolete_full_capture_before_booking(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    pause, old_captured, release_old, new_captured, release_new = (Event() for _ in range(5))

    class PausedPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            evidence = super().reconciliation(start_date, end_date, context)
            if pause.is_set() and not old_captured.is_set():
                old_captured.set()
                assert release_old.wait(5)
            elif pause.is_set() and not new_captured.is_set():
                new_captured.set()
                assert release_new.wait(5)
            return evidence

    scene.plugin = PausedPlugin
    with scene.open() as s, ThreadPoolExecutor(max_workers=2) as pool:
        _reconciliation(s, "2026-11-20")
        unit = s.setup_unit("重连隔离成交", 6000)
        run = s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = s.call("GET", f"plans?run_id={run}")["items"]
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        order_path = f"orders/{order['order_id']}"
        reservations_path = f"reservations?order_id={order['order_id']}"
        assert order["reconciliation"] == "tracking"
        assert s.call("GET", reservations_path)["items"][0]["status"] == "active"

        now = scene.clock.now()
        shares = plan["shares"]
        amount = Decimal(plan["limit_price"]) * shares
        scene.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                order["external_order_id"],
                now.strftime("%Y%m%d"),
                quantity=shares,
                filled=shares,
                price=plan["limit_price"],
                status="已成",
                cancelled=0,
                amount=amount,
            ),
        )
        scene.window.fills = (
            FillEvidence(
                ExternalOrderReference("test", now.date(), order["external_order_id"]),
                now.date(),
                "reconnect-fill",
                Security(Exchange.SZ, "000001"),
                Side.BUY,
                shares,
                amount,
                None,
                now,
            ),
        )
        scene.window.holdings = (position_fact("000001", "SZ", shares, 0),)
        scene.window.available_cash -= amount + max(Decimal(5), amount * Decimal("0.001"))

        pause.set()
        old_refresh = pool.submit(s.call, "POST", "account/refresh")
        try:
            assert old_captured.wait(2)
            reconnect = pool.submit(s.call, "POST", "terminal/connect")
            deadline = monotonic() + 2
            while monotonic() < deadline:
                status = next(r for r in s.call("GET", "status") if r["service"] == "reconciliation")
                if "重连" in (status["reason"] or ""):
                    break
            else:
                raise AssertionError("工作台未登记新的连接核对需求")
            release_old.set()
            assert new_captured.wait(2)
            stale = old_refresh.result(timeout=2)
            assert not stale["complete"] and "重连" in stale["checks"]["activity"]["reason"]
            assert s.call("GET", order_path)["filled_shares"] == 0
            assert s.call("GET", reservations_path)["items"][0]["status"] == "active"
            assert s.call("GET", f"units/{unit}")["cash"] == "6000"
        finally:
            release_old.set()
            release_new.set()
        assert reconnect.result(timeout=2)["state"] == "available"
        assert s.call("GET", order_path)["filled_shares"] == shares
        assert s.call("GET", reservations_path)["items"][0]["status"] == "consumed"
        assert len(scene.window.commands) == 1


def test_incomplete_history_waits_for_evidence_and_keeps_successful_coverage(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    ranges: list[tuple[str, str]] = []
    missing = False

    class HistoryPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
            ranges.append((start_date.isoformat(), end_date.isoformat()))
            evidence = super().activity(start_date, end_date, context)
            return replace(evidence, complete=False, reason="历史委托缺页，须补充证据") if missing else evidence

    scene.plugin = HistoryPlugin
    with scene.open() as s:
        _reconciliation(s, "2026-11-20")
    scene.clock.at += timedelta(days=3)
    missing = True
    with scene.open() as s:
        end = monotonic() + 2
        while monotonic() < end:
            failure = s.call("GET", "account/reconciliation")
            if failure and not failure["complete"]:
                break
            sleep(0.01)
        else:
            raise AssertionError("历史缺页未进入待处理")
        assert failure["covered_through"] == "2026-11-20"
        assert failure["checks"]["activity"]["reason"] == "历史委托缺页，须补充证据"

        scene.clock.at += timedelta(minutes=1)
        s.wake_scheduler()
        end = monotonic() + 2
        while monotonic() < end:
            status = next(r for r in s.call("GET", "status") if r["service"] == "scheduler")
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == scene.clock.at:
                break
            s.wake_scheduler()
            sleep(0.005)
        assert ranges == [("2026-11-20", "2026-11-20"), ("2026-11-20", "2026-11-23")]
        missing = False
        assert s.call("POST", "account/refresh")["complete"]
        assert ranges[-1] == ("2026-11-20", "2026-11-23")


def test_startup_reconciles_existing_order_even_when_assets_fail(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    assets_available = True

    class TrackingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
            result = super().reconciliation(start_date, end_date, context)
            return result if assets_available else replace(result, account=None)

    scene.plugin = TrackingPlugin
    with scene.open() as s:
        _reconciliation(s, "2026-11-20")
        unit = s.setup_unit("保留原单", 6000)
        run = s.run(*s.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = s.call("GET", f"plans?run_id={run}")["items"]
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        assert order["reconciliation"] == "tracking"
        (reservation,) = s.call("GET", f"reservations?order_id={order['order_id']}")["items"]
        assert reservation["status"] == "active"
    scene.clock.at += timedelta(days=3)
    assets_available = False
    scene.window.orders = (
        order_fact(
            "000001",
            "SZ",
            "买入",
            order["external_order_id"],
            "20261120",
            quantity=plan["shares"],
            filled=0,
            price=plan["limit_price"],
            status="已撤",
            cancelled=plan["shares"],
            amount=0,
        ),
    )
    with scene.open() as s:
        end = monotonic() + 2
        while monotonic() < end:
            failure = s.call("GET", "account/reconciliation")
            if failure and not failure["complete"]:
                break
            sleep(0.01)
        else:
            raise AssertionError("启动核对未保存读取失败")
        assert failure["covered_through"] == "2026-11-20"
        assert s.call("GET", f"orders/{order['order_id']}")["reconciliation"] == "reconciled"
        (released,) = s.call("GET", f"reservations?order_id={order['order_id']}")["items"]
        assert released["status"] == "released"
        assert len(scene.window.commands) == 1
