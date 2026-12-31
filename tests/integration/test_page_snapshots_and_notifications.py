from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tradedag_sdk import ConfigValue, PluginContext
from tradedag_sdk.terminal import AccountEvidence, OrderRequest, SendEvidence, SendGate, StopSignal

from tests.support.scenes import BASE, Scene, source, trade
from tests.support.terminal_fake import OfflinePlugin, fill_fact, offline_descriptor, order_fact, position_fact
from tradedag.http.routes.events import event_stream
from tradedag.http.routes.pending import INVALID_LIMIT
from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.platform.events import ChangeFeed
from tradedag.runtime.workbench import open_workbench
from tradedag.trading.execution._sql import ExecutionStore
from tradedag.trading.models import Fill, TerminalOrderEvidence


async def _wait_sse_topics(stream: AsyncIterator[str], expected: set[str], *, timeout: float = 3.0) -> set[str]:
    collected: set[str] = set()
    async with asyncio.timeout(timeout):
        while not expected <= collected:
            frame = await anext(stream)
            if frame == ": heartbeat\n\n":
                continue
            assert frame.startswith("event: change\ndata: "), f"期望变更事件帧，实际收到：{frame!r}"
            collected.update(json.loads(frame.split("data: ", 1)[1]))
    return collected


@contextmanager
def _open_quiet_scene(scene: Scene, *, change_feed: ChangeFeed | None = None) -> Generator[Scene]:
    scene.scheduler_wake.clear()
    with (
        open_workbench(
            scene.path,
            port=9001,
            clock=scene.clock,
            plugins=(offline_descriptor(scene.plugin), scene.sources_plugin, scene.market_plugin),
            change_feed=change_feed,
            scheduler_interval=60.0,
            reconciliation_interval=60.0,
            scheduler_wake=scene.scheduler_wake,
            synchronous="OFF",
        ) as app,
        TestClient(
            app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE}
        ) as http,
    ):
        scene.http = http
        yield scene


def test_pending_overview_preserves_ordering_limits_and_explicit_pre_read_expiry(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "pending_order")
    scene.auction_codes = ["000001"]
    terminal_account_reads: list[datetime] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
            terminal_account_reads.append(self.clock.now())
            return super().account(deadline, stop=stop)

    scene.plugin = CountingPlugin
    feed = ChangeFeed()
    with _open_quiet_scene(scene, change_feed=feed) as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("排序限额单元", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])

        cancelled_ids: list[str] = []
        for _ in range(INVALID_LIMIT + 1):
            s.clock.at += timedelta(seconds=2)
            s.run(wid, rev)
            (pending_item,) = s.call("GET", "plans?status=pending")["items"]
            s.call("POST", f"plans/{pending_item['plan_id']}/cancel")
            cancelled_ids.append(pending_item["plan_id"])

        wid_other, rev_other = s.graph({"source": source("morning_star"), "buy": trade(unit)}, [("source", "buy")])
        s.clock.at += timedelta(seconds=2)
        s.run(wid_other, rev_other)
        s.clock.at += timedelta(seconds=5)
        s.run(wid, rev)

        reads_before_queries = len(terminal_account_reads)

        tx_events: list[str] = []
        real_uow = app.state.execution.uow
        trace_request = ContextVar("trace_request", default=False)

        def traced_get(path: str) -> dict[str, Any]:
            token = trace_request.set(True)
            try:
                return s.call("GET", path)
            finally:
                trace_request.reset(token)

        def record(event: str) -> None:
            if trace_request.get():
                tx_events.append(event)

        class TrackingUow:
            @contextmanager
            def read(self) -> Generator[ReadTx]:
                record("read_enter")
                with real_uow.read() as tx:
                    yield tx
                record("read_exit")

            @contextmanager
            def write(self) -> Generator[WriteTx]:
                record("write_enter")
                with real_uow.write() as tx:
                    yield tx
                record("write_exit")

        app.state.execution.uow = TrackingUow()
        try:
            overview = traced_get("pending")
            assert len(terminal_account_reads) == reads_before_queries
            assert [p["plan_id"] for p in overview["invalid_plans"]] == list(reversed(cancelled_ids))[:INVALID_LIMIT]
            pending_plans = overview["pending_plans"]
            assert all(
                plan["position"]["security"]["name"] == "样本" for plan in pending_plans + overview["invalid_plans"]
            )
            assert s.call("GET", f"plans/{cancelled_ids[0]}")["position"]["security"]["name"] == "样本"
            assert len(pending_plans) == 2
            assert pending_plans[0]["deadline"] < pending_plans[1]["deadline"]
            assert [u["unit_id"] for u in overview["units"]] == [unit]
            assert {w["workflow_id"] for w in overview["workflows"]} == {wid, wid_other}
            assert tx_events == ["read_enter", "read_exit", "read_enter", "read_exit"]

            first_plan_id = pending_plans[0]["plan_id"]
            second_plan_id = pending_plans[1]["plan_id"]
            s.clock.at = datetime.fromisoformat(pending_plans[0]["deadline"])
            tx_events.clear()

            async def observe_expiry_on_pending_get() -> dict[str, Any]:
                stream = event_stream(feed, heartbeat_seconds=0.15)
                try:
                    assert await anext(stream) == ": connected\n\n"
                    result = traced_get("pending")
                    await _wait_sse_topics(stream, {"plans"})
                    return result
                finally:
                    await stream.aclose()

            after_first_expiry = asyncio.run(observe_expiry_on_pending_get())
            assert [p["plan_id"] for p in after_first_expiry["pending_plans"]] == [second_plan_id]
            assert after_first_expiry["invalid_plans"][0]["plan_id"] == first_plan_id
            assert after_first_expiry["invalid_plans"][0]["reason"] == "固定计划已过期"
            assert tx_events == [
                "read_enter",
                "read_exit",
                "write_enter",
                "write_exit",
                "read_enter",
                "read_exit",
            ]

            s.clock.at = datetime.fromisoformat(pending_plans[1]["deadline"])
            tx_events.clear()
            expired_single = traced_get(f"plans/{second_plan_id}")
            assert (expired_single["status"], expired_single["reason"]) == ("invalid", "固定计划已过期")
            assert tx_events == ["read_enter", "read_exit", "write_enter", "write_exit"]
            assert len(terminal_account_reads) == reads_before_queries
        finally:
            app.state.execution.uow = real_uow


def test_pending_overview_shares_single_read_snapshot_under_concurrent_mutation(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "pending_snapshot")
    scene.auction_codes = ["000001"]
    with _open_quiet_scene(scene) as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("并发一致单元", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.run(wid, rev)
        (plan,) = s.call("GET", "plans?status=pending")["items"]

        execution = app.state.execution
        workflows = app.state.workflows
        ledger = app.state.ledger

        seen_tx_ids: dict[str, int] = {}
        reader_entered_snapshot = Event()
        writer_mutated = Event()
        allow_reader_finish = Event()

        orig_pending_plans = execution.pending_plans_in_tx
        orig_runs_in_tx = workflows.runs_in_tx
        orig_units = ledger.units
        orig_workflows_in_tx = workflows.workflows_in_tx
        orig_invalidate_unsent = execution.invalidate_unsent

        def traced_pending_plans(tx: ReadTx, *, limit: int | None = None) -> Any:
            seen_tx_ids["execution"] = id(tx)
            return orig_pending_plans(tx, limit=limit)

        def traced_runs(tx: ReadTx, *, status: str | None = None, offset: int = 0, limit: int = 50) -> Any:
            seen_tx_ids["runs"] = id(tx)
            return orig_runs_in_tx(tx, status=status, offset=offset, limit=limit)

        def traced_units(tx: ReadTx, unit_ids: tuple[str, ...]) -> Any:
            seen_tx_ids["ledger"] = id(tx)
            return orig_units(tx, unit_ids)

        def paused_workflows(tx: ReadTx, *, offset: int = 0, limit: int = 50) -> Any:
            seen_tx_ids["workflows"] = id(tx)
            if not reader_entered_snapshot.is_set():
                reader_entered_snapshot.set()
                assert allow_reader_finish.wait(timeout=3)
            return orig_workflows_in_tx(tx, offset=offset, limit=limit)

        def traced_invalidate_unsent(
            tx: WriteTx,
            workflow_id: str,
            reason: str,
            *,
            run_ids: Any = None,
            environment: Any = None,
        ) -> None:
            orig_invalidate_unsent(tx, workflow_id, reason, run_ids=run_ids, environment=environment)
            writer_mutated.set()

        execution.pending_plans_in_tx = traced_pending_plans
        workflows.runs_in_tx = traced_runs
        ledger.units = traced_units
        workflows.workflows_in_tx = paused_workflows
        execution.invalidate_unsent = traced_invalidate_unsent
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                reader_future = pool.submit(s.call, "GET", "pending")
                assert reader_entered_snapshot.wait(timeout=3)
                writer_future = pool.submit(
                    s.call, "PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": False}
                )
                assert writer_mutated.wait(timeout=3)
                allow_reader_finish.set()
                snapshot = reader_future.result(timeout=5)
                updated_wf = writer_future.result(timeout=5)
        finally:
            execution.pending_plans_in_tx = orig_pending_plans
            workflows.runs_in_tx = orig_runs_in_tx
            ledger.units = orig_units
            workflows.workflows_in_tx = orig_workflows_in_tx
            execution.invalidate_unsent = orig_invalidate_unsent

        assert set(seen_tx_ids) == {"execution", "runs", "ledger", "workflows"}
        assert len(set(seen_tx_ids.values())) == 1
        assert [p["plan_id"] for p in snapshot["pending_plans"]] == [plan["plan_id"]]
        assert snapshot["invalid_plans"] == []
        assert [w["live_authorized"] for w in snapshot["workflows"] if w["workflow_id"] == wid] == [True]
        assert updated_wf["live_authorized"] is False

        after = s.call("GET", "pending")
        assert after["pending_plans"] == []
        assert [p["plan_id"] for p in after["invalid_plans"]] == [plan["plan_id"]]
        assert [w["live_authorized"] for w in after["workflows"] if w["workflow_id"] == wid] == [False]


def test_plan_resources_and_unassigned_share_single_read_snapshot_under_concurrent_mutation(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "account_snapshot")
    scene.auction_codes = ["000001"]
    scene.window.holdings = (position_fact("000002", "SZ", 200, 200),)
    terminal_account_reads: list[datetime] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
            terminal_account_reads.append(self.clock.now())
            return super().account(deadline, stop=stop)

    scene.plugin = CountingPlugin
    with _open_quiet_scene(scene) as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("资源一致单元", 4000)
        refreshed = s.call("POST", "account/refresh")
        assert refreshed["complete"]
        reads_after_refresh = len(terminal_account_reads)

        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit, shares=300)}, [("source", "buy")])
        s.run(wid, rev)
        (plan,) = s.call("GET", "plans?status=pending")["items"]
        plan_id = plan["plan_id"]
        expected_reserve = Decimal(plan["limit_price"]) * plan["shares"] + Decimal(plan["estimated_fee"])
        assert expected_reserve == Decimal(3005)

        execution = app.state.execution
        account = app.state.account
        ledger = app.state.ledger

        plan_tx_ids: dict[str, int] = {}
        pr_entered = Event()
        pr_writer_mutated = Event()
        pr_allow_finish = Event()

        orig_get_plan_in_tx = execution.get_plan_in_tx
        orig_account_resources = account.account_resources
        orig_reserve = ledger.reserve

        def traced_get_plan(tx: ReadTx, pid: str) -> Any:
            plan_tx_ids["execution"] = id(tx)
            return orig_get_plan_in_tx(tx, pid)

        def paused_account_resources(tx: ReadTx, *, exclude_order_id: str | None = None) -> Any:
            if exclude_order_id is None and not pr_entered.is_set():
                plan_tx_ids["account"] = id(tx)
                pr_entered.set()
                assert pr_allow_finish.wait(timeout=3)
            return orig_account_resources(tx, exclude_order_id=exclude_order_id)

        def traced_reserve(tx: WriteTx, order_id: str, target_plan: Any, acct_resources: Any) -> Any:
            result = orig_reserve(tx, order_id, target_plan, acct_resources)
            pr_writer_mutated.set()
            return result

        execution.get_plan_in_tx = traced_get_plan
        account.account_resources = paused_account_resources
        ledger.reserve = traced_reserve
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                pr_reader = pool.submit(s.call, "GET", f"plans/{plan_id}/resources")
                assert pr_entered.wait(timeout=3)
                pr_writer = pool.submit(s.call, "POST", f"plans/{plan_id}/confirm")
                assert pr_writer_mutated.wait(timeout=3)
                pr_allow_finish.set()
                pr_before = pr_reader.result(timeout=5)
                confirmed_order = pr_writer.result(timeout=5)
        finally:
            execution.get_plan_in_tx = orig_get_plan_in_tx
            account.account_resources = orig_account_resources
            ledger.reserve = orig_reserve

        assert confirmed_order["external_order_id"] is not None
        assert set(plan_tx_ids) == {"execution", "account"}
        assert len(set(plan_tx_ids.values())) == 1
        assert Decimal(pr_before["unit_available_cash"]) == Decimal(4000)
        assert Decimal(pr_before["account_available_cash"]) == Decimal(60000)

        pr_after = s.call("GET", f"plans/{plan_id}/resources")
        assert Decimal(pr_after["unit_available_cash"]) == Decimal(4000) - expected_reserve
        assert Decimal(pr_after["account_available_cash"]) == Decimal(60000) - expected_reserve
        assert len(terminal_account_reads) == reads_after_refresh

        unassigned_tx_ids: dict[str, int] = {}
        ua_entered = Event()
        ua_writer_mutated = Event()
        ua_writer_ready = Event()

        orig_saved_resources = account.saved_resources
        orig_ledger_units = ledger.units
        orig_store_return_cash = ledger.store.return_unit_cash

        def traced_saved_resources(tx: ReadTx, *, exclude_order_id: str | None = None) -> Any:
            unassigned_tx_ids["account"] = id(tx)
            return orig_saved_resources(tx, exclude_order_id=exclude_order_id)

        def paused_ledger_units(tx: ReadTx, unit_ids: tuple[str, ...]) -> Any:
            if not unit_ids and not ua_entered.is_set():
                unassigned_tx_ids["ledger"] = id(tx)
                ua_entered.set()
                assert ua_writer_mutated.wait(timeout=3)
            return orig_ledger_units(tx, unit_ids)

        def traced_store_return_cash(tx: WriteTx, uid: str, new_unit_cash: Decimal, returned_amount: Decimal) -> None:
            ua_writer_ready.set()
            assert ua_entered.wait(timeout=3)
            orig_store_return_cash(tx, uid, new_unit_cash, returned_amount)
            ua_writer_mutated.set()

        account.saved_resources = traced_saved_resources
        ledger.units = paused_ledger_units
        ledger.store.return_unit_cash = traced_store_return_cash
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                ua_writer = pool.submit(s.call, "POST", f"units/{unit}/return-cash", {"amount": "500"})
                assert ua_writer_ready.wait(timeout=3)
                ua_reader = pool.submit(s.call, "GET", "account/unassigned")
                ua_before = ua_reader.result(timeout=5)
                updated_unit = ua_writer.result(timeout=5)
        finally:
            account.saved_resources = orig_saved_resources
            ledger.units = orig_ledger_units
            ledger.store.return_unit_cash = orig_store_return_cash

        assert set(unassigned_tx_ids) == {"account", "ledger"}
        assert len(set(unassigned_tx_ids.values())) == 1
        assert Decimal(ua_before["cash"]) == Decimal(56000)
        assert Decimal(updated_unit["cash"]) == Decimal(3500)

        ua_after = s.call("GET", "account/unassigned")
        assert Decimal(ua_after["cash"]) == Decimal(56500)
        acct_res_after = s.call("GET", "account/resources")
        assert Decimal(acct_res_after["available_cash"]) == Decimal(60000) - expected_reserve
        assert len(terminal_account_reads) == reads_after_refresh


def test_notification_feed_post_commit_visibility_across_topics(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "notify_topics")
    scene.auction_codes = ["000001"]
    feed = ChangeFeed()
    with scene.open(change_feed=feed) as s:
        base_unit = s.setup_unit("基准单元", 6000)

        async def verify_all_topics() -> None:
            stream = event_stream(feed, heartbeat_seconds=0.15)
            try:
                assert await anext(stream) == ": connected\n\n"

                created_unit = s.call(
                    "POST",
                    "units",
                    {"environment": "live", "name": "通知单元", "max_holdings": 1},
                )
                await _wait_sse_topics(stream, {"account"})
                assert any(u["unit_id"] == created_unit["unit_id"] for u in s.call("GET", "units")["items"])

                formula_body = {
                    "formula_id": "notify_score",
                    "name": "通知测试公式",
                    "text": "值:1;",
                    "parameters": [],
                    "outputs": [{"name": "值", "kind": "number"}],
                }
                s.call("PUT", "formulas/notify_score", formula_body)
                await _wait_sse_topics(stream, {"formulas"})
                assert s.call("GET", "formulas/notify_score")["name"] == "通知测试公式"

                wid, rev = s.graph({"source": source("auction_long"), "buy": trade(base_unit)}, [("source", "buy")])
                await _wait_sse_topics(stream, {"workflows"})
                assert s.call("GET", f"workflows/{wid}")["live_authorized"] is True

                run_id = s.run(wid, rev)
                await _wait_sse_topics(stream, {"runs", "plans"})
                pending = s.call("GET", "pending")
                assert "recent_runs" not in pending
                assert any(r["run_id"] == run_id for r in s.call("GET", "runs")["items"])
                assert len(pending["pending_plans"]) == 1
                plan_id = pending["pending_plans"][0]["plan_id"]

                order = s.call("POST", f"plans/{plan_id}/confirm")
                await _wait_sse_topics(stream, {"orders", "plans", "account"})
                assert s.call("GET", f"orders/{order['order_id']}")["plan_id"] == plan_id
                assert s.call("GET", f"plans/{plan_id}")["status"] == "submitted"
                assert Decimal(s.call("GET", "account/resources")["available_cash"]) < Decimal(60000)

                s.call("POST", "terminal/connect")
                await _wait_sse_topics(stream, {"status"})
                assert s.call("GET", "status")
            finally:
                await stream.aclose()

        asyncio.run(verify_all_topics())


def test_noop_writes_full_rollbacks_and_savepoint_rollbacks_emit_zero_notifications(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "notify_silence")
    scene.auction_codes = ["000001"]
    feed = ChangeFeed()
    with _open_quiet_scene(scene, change_feed=feed) as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("静默通知单元", 6000)
        fee_rule = s.call("GET", "account/fee-rule")
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])

        s.run(wid, rev)
        (cancel_plan,) = s.call("GET", "plans?status=pending")["items"]
        cancelled_id = cancel_plan["plan_id"]
        s.call("POST", f"plans/{cancelled_id}/cancel")

        s.clock.at += timedelta(seconds=2)
        s.run(wid, rev)
        (fill_plan,) = s.call("GET", "plans?status=pending")["items"]
        order = s.call("POST", f"plans/{fill_plan['plan_id']}/confirm")
        oid = order["order_id"]
        contract = order["external_order_id"]
        day = s.clock.now().strftime("%Y%m%d")
        shares = fill_plan["shares"]
        amount = Decimal(fill_plan["limit_price"]) * shares
        s.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                contract,
                day,
                quantity=shares,
                filled=shares,
                price=fill_plan["limit_price"],
                status="已成",
                cancelled=0,
                amount=amount,
            ),
        )
        s.window.fills = (
            fill_fact(
                "000001",
                "SZ",
                "买入",
                contract,
                day,
                filled_day=day,
                identity="F1",
                quantity=shares,
                amount=amount,
            ),
        )
        reconciled = s.call("POST", f"orders/{oid}/query")
        assert reconciled["reconciliation"] == "reconciled"
        evidence_before = s.call("GET", f"orders/{oid}/evidence")
        unit_before = s.call("GET", f"units/{unit}")

        async def verify_zero_spurious_notifications() -> None:
            stream = event_stream(feed, heartbeat_seconds=0.15)
            try:
                assert await anext(stream) == ": connected\n\n"

                async def assert_silent() -> None:
                    frame = await asyncio.wait_for(anext(stream), timeout=2)
                    assert frame == ": heartbeat\n\n", f"不应发出虚假变更通知，实际收到：{frame!r}"

                assert s.call("PUT", "account/fee-rule", fee_rule) == fee_rule
                assert s.call("POST", f"plans/{cancelled_id}/cancel")["status"] == "invalid"
                assert s.call("GET", "pending")["pending_plans"] == []
                await assert_silent()

                overdraw = s.http.post(
                    f"units/{unit}/return-cash",
                    headers={"Idempotency-Key": "overdraw-1"},
                    json={"amount": "999999"},
                )
                assert overdraw.status_code == 409
                conflicting_json = {
                    "evidence_id": "manual-conflict-1",
                    "order_id": oid,
                    "external_order_id": contract,
                    "observed_at": s.clock.now().isoformat(),
                    "trading_date": s.clock.now().date().isoformat(),
                    "source_reference": "冲突补录",
                    "fact": "rejected",
                    "cumulative_shares": 0,
                    "cancelled_shares": shares,
                    "fills": [],
                }
                rejected_ev = s.http.post(
                    f"orders/{oid}/evidence",
                    headers={"Idempotency-Key": "conflict-ev-1"},
                    json=conflicting_json,
                )
                assert rejected_ev.status_code == 422
                assert s.call("GET", f"units/{unit}") == unit_before
                assert s.call("GET", f"orders/{oid}/evidence") == evidence_before
                await assert_silent()

                conflicting_collection_evidence = TerminalOrderEvidence(
                    evidence_id="sp-conflict-1",
                    order_id=oid,
                    external_order_id=contract,
                    observed_at=s.clock.now() + timedelta(seconds=1),
                    trading_date=s.clock.now().date(),
                    source_reference="冲突采集观察",
                    fact="filled",
                    cumulative_shares=shares,
                    cancelled_shares=0,
                    fills=(
                        Fill(
                            "F-CONFLICT",
                            oid,
                            contract,
                            s.clock.now().date(),
                            100,
                            Decimal(900),
                        ),
                    ),
                    cumulative_amount=amount,
                )
                observation = app.state.execution.observe_collection(oid, conflicting_collection_evidence, None)
                assert observation.conflict is True
                assert s.call("GET", f"orders/{oid}") == reconciled
                assert s.call("GET", f"orders/{oid}/evidence") == evidence_before
                assert s.call("GET", f"units/{unit}") == unit_before
                await assert_silent()
            finally:
                await stream.aclose()

        asyncio.run(verify_zero_spurious_notifications())


def test_pending_overview_exposes_authorized_plans_unknown_and_evidence_orders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "pending_queues")
    scene.auction_codes = ["000001"]
    fail_send = False
    orig_send = scene.window.send

    def controlled_send(request: OrderRequest, gate: SendGate) -> SendEvidence:
        if fail_send:
            orig_send(request, gate)
            raise TimeoutError("回报超时")
        return orig_send(request, gate)

    monkeypatch.setattr(scene.window, "send", controlled_send)
    with _open_quiet_scene(scene) as s:
        app = cast(FastAPI, s.http.app)
        exec_store = ExecutionStore()
        unit_a = s.setup_unit("队列甲", 6000)
        unit_b = s.setup_unit("队列乙", 6000)
        unit_c = s.setup_unit("队列丙", 6000)
        wid_a, rev_a = s.graph({"source": source("auction_long"), "buy": trade(unit_a)}, [("source", "buy")])
        wid_b, rev_b = s.graph({"source": source("morning_star"), "buy": trade(unit_b)}, [("source", "buy")])
        wid_c1, rev_c1 = s.graph(
            {"source": source("auction_long"), "buy": trade(unit_c, confirmation="auto")},
            [("source", "buy")],
        )
        wid_c2, rev_c2 = s.graph(
            {"source": source("morning_star"), "buy": trade(unit_c, confirmation="auto")},
            [("source", "buy")],
        )

        s.run(wid_a, rev_a, advance_clock=False)
        (plan_a,) = s.call("GET", f"plans?unit_id={unit_a}&status=pending")["items"]
        tracking_order = s.call("POST", f"plans/{plan_a['plan_id']}/confirm")
        assert tracking_order["reconciliation"] == "tracking"
        with app.state.execution.uow.write() as tx:
            saved_order = exec_store.get_order(tx, tracking_order["order_id"])
            exec_store.save_order(tx, replace(saved_order, send_state="possibly_sent"))

        fail_send = True
        s.run(wid_b, rev_b, advance_clock=False)
        (plan_b,) = s.call("GET", f"plans?unit_id={unit_b}&status=pending")["items"]
        evidence_order = s.call("POST", f"plans/{plan_b['plan_id']}/confirm")
        assert evidence_order["reconciliation"] == "needs_evidence"

        app.state.execution._on_authorized_plans = None
        s.run(wid_c1, rev_c1, advance_clock=False)
        s.clock.at += timedelta(seconds=1)
        s.run(wid_c2, rev_c2, advance_clock=False)
        s.advance(s.clock.at)

        overview = s.call("GET", "pending")
        summary = s.call("GET", "orders/summary")
        assert [o["order_id"] for o in overview["unknown_orders"]] == [tracking_order["order_id"]]
        assert [o["order_id"] for o in overview["evidence_orders"]] == [evidence_order["order_id"]]
        assert (summary["tracking"], summary["needs_evidence"], summary["possibly_sent"]) == (1, 1, 1)
        assert len(overview["authorized_plans"]) == 2
        assert overview["authorized_plans"][0]["deadline"] < overview["authorized_plans"][1]["deadline"]
