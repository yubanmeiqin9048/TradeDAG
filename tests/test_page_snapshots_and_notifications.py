"""
待处理页、执行状态页与账户页的一致快照查询、明确到期写阶段、提交后通知可见性与架构边界测试。
"""

from __future__ import annotations

import ast
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import sleep
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.host import open_workbench
from app.plugin_api import ConfigValue, PluginContext
from app.plugin_api.terminal import AccountEvidence, CommandContext
from contracts.execution import Fill, OrderEvidence
from contracts.runtime import ReadTx
from management.events import ChangeFeed
from management.pending import INVALID_LIMIT
from storage.execution import ExecutionStore
from tests.terminal_fake import OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_trading_journeys import BASE, Scene, source, trade

ROOT = Path(__file__).resolve().parent.parent


@contextmanager
def _open_quiet_scene(scene: Scene, *, change_feed: ChangeFeed | None = None):
    """
    以长周期后台间隔打开真实工作台，确保精确校验 HTTP 请求线程的事务序列与静默通知窗口时不受后台轮询干扰。
    """
    scene.scheduler_wake.clear()
    with (
        open_workbench(
            scene.path,
            port=9001,
            clock=scene.clock,
            plugins=(scene.plugin, scene.sources_plugin, scene.market_plugin),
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


def _read_sse_topics(chunk: str) -> list[str]:
    assert chunk.startswith("event: change\ndata: "), f"期望变更事件帧，实际收到：{chunk!r}"
    return cast(list[str], json.loads(chunk.split("data: ", 1)[1]))


def test_page_aggregation_and_api_modules_have_no_direct_store_table_or_sql_access() -> None:
    """
    待处理、执行状态、账本与账户 HTTP 聚合层只组合业务服务接口，不直接访问跨业务存储实现、表或原始 SQL。
    """
    targets = (
        *sorted((ROOT / "management").rglob("*.py")),
        ROOT / "execution_rules" / "api.py",
        ROOT / "portfolio" / "api.py",
        ROOT / "account" / "api.py",
    )
    forbidden_modules = (
        "execution_rules.store",
        "storage._legacy_bridge",
        "storage.execution",
        "storage.portfolio",
        "storage.account",
        "storage.workflows",
        "storage.formulas",
        "storage.sources",
        "storage.tx",
        "storage.database",
    )
    sql_prefixes = ("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "CREATE TABLE", "CREATE TRIGGER")
    table_names = (
        "ex_batch",
        "ex_plan",
        "ex_order",
        "ex_fill",
        "ex_evidence",
        "ex_origin",
        "ex_decision",
        "wf_workflows",
        "wf_runs",
        "wb_unit",
        "wb_lot",
        "wb_reservation",
        "wb_account",
        "wb_account_baseline",
        "wb_collection",
        "wb_reconciliation",
        "wb_collection_blocker",
    )

    for path in targets:
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "sqlite3", f"{rel} 不应直接导入 sqlite3"
                    for prefix in forbidden_modules:
                        assert alias.name != prefix and not alias.name.startswith(prefix + "."), (
                            f"{rel} 不应导入底层或跨业务存储模块 {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module
                if mod == "sqlite3":
                    # management/http.py 仅注册 FastAPI 的 DatabaseError 统一异常映射。
                    assert rel == "management/http.py" and [a.name for a in node.names] == ["DatabaseError"], (
                        f"{rel} 不应导入 sqlite3.{[a.name for a in node.names]}"
                    )
                    continue
                for prefix in forbidden_modules:
                    assert mod != prefix and not mod.startswith(prefix + "."), (
                        f"{rel} 不应导入底层或跨业务存储模块 {mod}"
                    )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                stripped = node.value.lstrip()
                upper = stripped.upper()
                assert not any(upper.startswith(prefix) for prefix in sql_prefixes), (
                    f"{rel} 不应包含原始 SQL：{node.value!r}"
                )
                assert stripped not in table_names, f"{rel} 不应直接引用存储表名：{node.value!r}"


def test_pending_overview_preserves_ordering_limits_and_explicit_pre_read_expiry(tmp_path: Path) -> None:
    """
    验证待处理聚合保留既有序号与条数限制，且到期计划先在显式写阶段落盘后再进入单一只读快照，不触发外部采集。
    """
    scene = Scene(tmp_path / "pending_order")
    scene.auction_codes = ["000001"]
    terminal_account_reads: list[datetime] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            terminal_account_reads.append(self.clock.now())
            return super().account(context)

    scene.plugin = CountingPlugin
    feed = ChangeFeed()
    with _open_quiet_scene(scene, change_feed=feed) as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("排序限额单元", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])

        # 依次生成并取消 7 条失效计划（大于 INVALID_LIMIT=6），验证倒序与 6 条上限。
        cancelled_ids: list[str] = []
        for _ in range(INVALID_LIMIT + 1):
            s.clock.at += timedelta(seconds=2)
            s.run(wid, rev)
            (pending_item,) = s.call("GET", "plans?status=pending")["items"]
            s.call("POST", f"plans/{pending_item['plan_id']}/cancel")
            cancelled_ids.append(pending_item["plan_id"])

        # 再生成两条不同证券、不同截止时间的待确认计划（morning_star -> 000002；auction_long -> 000001），验证升序排列。
        wid_other, rev_other = s.graph({"source": source("morning_star"), "buy": trade(unit)}, [("source", "buy")])
        s.clock.at += timedelta(seconds=2)
        s.run(wid_other, rev_other)
        s.clock.at += timedelta(seconds=5)
        s.run(wid, rev)

        reads_before_queries = len(terminal_account_reads)

        # 追踪事务序列，确认未到期时不开启写事务；到期时写阶段先于只读快照执行，绝无读内嵌套写。
        tx_events: list[str] = []
        real_uow = app.state.execution.uow

        class TrackingUow:
            @contextmanager
            def read(self):
                tx_events.append("read_enter")
                with real_uow.read() as tx:
                    yield tx
                tx_events.append("read_exit")

            @contextmanager
            def write(self):
                tx_events.append("write_enter")
                with real_uow.write() as tx:
                    yield tx
                tx_events.append("write_exit")

        app.state.execution.uow = TrackingUow()
        try:
            overview = s.call("GET", "pending")
            assert len(terminal_account_reads) == reads_before_queries
            assert [p["plan_id"] for p in overview["invalid_plans"]] == list(reversed(cancelled_ids))[:INVALID_LIMIT]
            pending_plans = overview["pending_plans"]
            assert len(pending_plans) == 2
            assert pending_plans[0]["deadline"] < pending_plans[1]["deadline"]
            assert [u["unit_id"] for u in overview["units"]] == [unit]
            assert {w["workflow_id"] for w in overview["workflows"]} == {wid, wid_other}
            # 未到期时：expire_due_plans 只读检查 + pending_overview 单次只读快照，零写事务。
            assert tx_events == ["read_enter", "read_exit", "read_enter", "read_exit"]

            # 推进时钟令最早一条待确认计划到期，但不让第二条到期。
            first_plan_id = pending_plans[0]["plan_id"]
            second_plan_id = pending_plans[1]["plan_id"]
            s.clock.at = datetime.fromisoformat(pending_plans[0]["deadline"])
            tx_events.clear()

            async def observe_expiry_on_pending_get() -> dict[str, Any]:
                stream = feed.stream(heartbeat_seconds=0.15)
                try:
                    assert await anext(stream) == ": connected\n\n"
                    result = s.call("GET", "pending")
                    topics = _read_sse_topics(await asyncio.wait_for(anext(stream), timeout=3))
                    assert "plans" in topics
                    return result
                finally:
                    await stream.aclose()

            after_first_expiry = asyncio.run(observe_expiry_on_pending_get())
            assert [p["plan_id"] for p in after_first_expiry["pending_plans"]] == [second_plan_id]
            assert after_first_expiry["invalid_plans"][0]["plan_id"] == first_plan_id
            assert after_first_expiry["invalid_plans"][0]["reason"] == "固定计划已过期"
            # 明确顺序：预检 read -> 到期落盘 write（已完全退出）-> 单次只读聚合 read。
            assert tx_events == [
                "read_enter",
                "read_exit",
                "write_enter",
                "write_exit",
                "read_enter",
                "read_exit",
            ]

            # 推进时钟令第二条计划到期，验证 GET /plans/{plan_id} 同样在读事务外独立完成到期写阶段。
            s.clock.at = datetime.fromisoformat(pending_plans[1]["deadline"])
            tx_events.clear()
            expired_single = s.call("GET", f"plans/{second_plan_id}")
            assert (expired_single["status"], expired_single["reason"]) == ("invalid", "固定计划已过期")
            assert tx_events == ["read_enter", "read_exit", "write_enter", "write_exit"]
            assert len(terminal_account_reads) == reads_before_queries
        finally:
            app.state.execution.uow = real_uow


def test_pending_overview_shares_single_read_snapshot_under_concurrent_mutation(tmp_path: Path) -> None:
    """
    验证待处理页在并发写事务（撤权并同时失效未发计划）进行期间共享同一只读事务句柄与快照，绝不返回撕裂视图。
    """
    scene = Scene(tmp_path / "pending_snapshot")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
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
        writer_entered = Event()
        allow_reader_finish = Event()

        orig_pending_plans = execution.pending_plans_in_tx
        orig_runs_in_tx = workflows.runs_in_tx
        orig_units = ledger.units
        orig_workflows_in_tx = workflows.workflows_in_tx
        orig_authorize = workflows.authorize

        def traced_pending_plans(tx: ReadTx, *, limit: int | None = None):
            seen_tx_ids["execution"] = id(tx)
            return orig_pending_plans(tx, limit=limit)

        def traced_runs(tx: ReadTx, *, status: str | None = None, offset: int = 0, limit: int = 50):
            seen_tx_ids["runs"] = id(tx)
            return orig_runs_in_tx(tx, status=status, offset=offset, limit=limit)

        def traced_units(tx: ReadTx, unit_ids: tuple[str, ...]):
            seen_tx_ids["ledger"] = id(tx)
            return orig_units(tx, unit_ids)

        def paused_workflows(tx: ReadTx, *, offset: int = 0, limit: int = 50):
            seen_tx_ids["workflows"] = id(tx)
            if not reader_entered_snapshot.is_set():
                reader_entered_snapshot.set()
                assert allow_reader_finish.wait(timeout=3)
            return orig_workflows_in_tx(tx, offset=offset, limit=limit)

        def traced_authorize(workflow_id: str, authorized: bool):
            writer_entered.set()
            return orig_authorize(workflow_id, authorized)

        execution.pending_plans_in_tx = traced_pending_plans
        workflows.runs_in_tx = traced_runs
        ledger.units = traced_units
        workflows.workflows_in_tx = paused_workflows
        workflows.authorize = traced_authorize
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                reader_future = pool.submit(s.call, "GET", "pending")
                assert reader_entered_snapshot.wait(timeout=3)
                # 读快照已持有（pending_plans 已读完）；并发线程发起整图撤权（同事务改写工作流授权并失效计划）。
                writer_future = pool.submit(s.call, "PUT", f"workflows/{wid}/authorization", {"authorized": False})
                assert writer_entered.wait(timeout=3)
                sleep(0.05)
                allow_reader_finish.set()
                snapshot = reader_future.result(timeout=5)
                updated_wf = writer_future.result(timeout=5)
        finally:
            execution.pending_plans_in_tx = orig_pending_plans
            workflows.runs_in_tx = orig_runs_in_tx
            ledger.units = orig_units
            workflows.workflows_in_tx = orig_workflows_in_tx
            workflows.authorize = orig_authorize

        # 全部参与方共享同一个 ReadTx 句柄，快照呈现一致的变更前状态（绝不出现“计划仍待确认但工作流已撤权”的撕裂）。
        assert set(seen_tx_ids) == {"execution", "runs", "ledger", "workflows"}
        assert len(set(seen_tx_ids.values())) == 1
        assert [p["plan_id"] for p in snapshot["pending_plans"]] == [plan["plan_id"]]
        assert snapshot["invalid_plans"] == []
        assert [w["authorized"] for w in snapshot["workflows"] if w["workflow_id"] == wid] == [True]
        assert updated_wf["authorized"] is False

        # 并发写提交后，下一次待处理聚合同时看到撤权与计划失效。
        after = s.call("GET", "pending")
        assert after["pending_plans"] == []
        assert [p["plan_id"] for p in after["invalid_plans"]] == [plan["plan_id"]]
        assert [w["authorized"] for w in after["workflows"] if w["workflow_id"] == wid] == [False]


def test_plan_resources_and_unassigned_share_single_read_snapshot_under_concurrent_mutation(tmp_path: Path) -> None:
    """
    验证计划资源与未分配资产在并发资金/预占变动期间共享同一只读事务句柄与快照，绝不返回撕裂视图且不触发外部采集。
    """
    scene = Scene(tmp_path / "account_snapshot")
    scene.auction_codes = ["000001"]
    scene.window.holdings = (position_fact("000002", "SZ", 200, 200),)
    terminal_account_reads: list[datetime] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            terminal_account_reads.append(self.clock.now())
            return super().account(context)

    scene.plugin = CountingPlugin
    with scene.open() as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("资源一致单元", 4000)
        refreshed = s.call("POST", "account/refresh")
        assert refreshed["complete"]
        reads_after_refresh = len(terminal_account_reads)

        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.run(wid, rev)
        (plan,) = s.call("GET", "plans?status=pending")["items"]
        plan_id = plan["plan_id"]
        expected_reserve = Decimal(plan["limit_price"]) * plan["shares"] + Decimal(plan["estimated_fee"])
        assert expected_reserve == Decimal(3005)

        execution = app.state.execution
        account = app.state.account
        ledger = app.state.ledger

        # 场景 1：GET /plans/{plan_id}/resources 共享单一 ReadTx，与并发 confirm_plan 不产生撕裂。
        plan_tx_ids: dict[str, int] = {}
        pr_entered = Event()
        pr_writer_entered = Event()
        pr_allow_finish = Event()

        orchestrator = app.state.orchestrator
        orig_get_plan_in_tx = execution.get_plan_in_tx
        orig_account_resources = account.account_resources
        orig_confirm_plan = orchestrator.confirm_plan

        def traced_get_plan(tx: ReadTx, pid: str):
            plan_tx_ids["execution"] = id(tx)
            return orig_get_plan_in_tx(tx, pid)

        def paused_account_resources(tx: ReadTx, *, exclude_order_id: str | None = None):
            if exclude_order_id is None and not pr_entered.is_set():
                plan_tx_ids["account"] = id(tx)
                pr_entered.set()
                assert pr_allow_finish.wait(timeout=3)
            return orig_account_resources(tx, exclude_order_id=exclude_order_id)

        def traced_confirm(pid: str):
            pr_writer_entered.set()
            return orig_confirm_plan(pid)

        execution.get_plan_in_tx = traced_get_plan
        account.account_resources = paused_account_resources
        orchestrator.confirm_plan = traced_confirm
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                pr_reader = pool.submit(s.call, "GET", f"plans/{plan_id}/resources")
                assert pr_entered.wait(timeout=3)
                pr_writer = pool.submit(s.call, "POST", f"plans/{plan_id}/confirm")
                assert pr_writer_entered.wait(timeout=3)
                sleep(0.05)
                pr_allow_finish.set()
                pr_before = pr_reader.result(timeout=5)
                confirmed_order = pr_writer.result(timeout=5)
        finally:
            execution.get_plan_in_tx = orig_get_plan_in_tx
            account.account_resources = orig_account_resources
            orchestrator.confirm_plan = orig_confirm_plan

        assert confirmed_order["external_order_id"] is not None
        assert set(plan_tx_ids) == {"execution", "account"}
        assert len(set(plan_tx_ids.values())) == 1
        assert Decimal(pr_before["unit_available_cash"]) == Decimal(4000)
        assert Decimal(pr_before["account_available_cash"]) == Decimal(60000)

        pr_after = s.call("GET", f"plans/{plan_id}/resources")
        assert Decimal(pr_after["unit_available_cash"]) == Decimal(4000) - expected_reserve
        assert Decimal(pr_after["account_available_cash"]) == Decimal(60000) - expected_reserve
        assert len(terminal_account_reads) == reads_after_refresh

        # 场景 2：GET /account/unassigned 共享单一 ReadTx，与并发 return-cash 不产生未分配现金撕裂。
        unassigned_tx_ids: dict[str, int] = {}
        ua_entered = Event()
        ua_writer_entered = Event()
        ua_allow_finish = Event()

        orig_saved_resources = account.saved_resources
        orig_ledger_units = ledger.units
        orig_return_cash = ledger.return_unit_cash

        def traced_saved_resources(tx: ReadTx, *, exclude_order_id: str | None = None):
            unassigned_tx_ids["account"] = id(tx)
            return orig_saved_resources(tx, exclude_order_id=exclude_order_id)

        def paused_ledger_units(tx: ReadTx, unit_ids: tuple[str, ...]):
            if not unit_ids and not ua_entered.is_set():
                unassigned_tx_ids["ledger"] = id(tx)
                ua_entered.set()
                assert ua_allow_finish.wait(timeout=3)
            return orig_ledger_units(tx, unit_ids)

        def traced_return_cash(uid: str, amount: Decimal):
            ua_writer_entered.set()
            return orig_return_cash(uid, amount)

        account.saved_resources = traced_saved_resources
        ledger.units = paused_ledger_units
        ledger.return_unit_cash = traced_return_cash
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                ua_reader = pool.submit(s.call, "GET", "account/unassigned")
                assert ua_entered.wait(timeout=3)
                ua_writer = pool.submit(s.call, "POST", f"units/{unit}/return-cash", {"amount": "500"})
                assert ua_writer_entered.wait(timeout=3)
                sleep(0.05)
                ua_allow_finish.set()
                ua_before = ua_reader.result(timeout=5)
                updated_unit = ua_writer.result(timeout=5)
        finally:
            account.saved_resources = orig_saved_resources
            ledger.units = orig_ledger_units
            ledger.return_unit_cash = orig_return_cash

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
    """
    通过公开通知流（ChangeFeed/SSE）与业务 HTTP 查询验证 7 类主题的提交后可见性。
    """
    scene = Scene(tmp_path / "notify_topics")
    scene.auction_codes = ["000001"]
    feed = ChangeFeed()
    with scene.open(change_feed=feed) as s:
        # 先预置费用规则、账户刷新与初始单元，让后台初始状态变更稳定下来。
        base_unit = s.setup_unit("基准单元", 6000)

        async def verify_all_topics() -> None:
            stream = feed.stream(heartbeat_seconds=0.15)
            try:
                assert await anext(stream) == ": connected\n\n"

                async def next_topics_until(expected: set[str]) -> set[str]:
                    collected: set[str] = set()
                    for _ in range(10):
                        frame = await asyncio.wait_for(anext(stream), timeout=3)
                        if frame == ": heartbeat\n\n":
                            continue
                        collected.update(_read_sse_topics(frame))
                        if expected <= collected:
                            return collected
                    raise AssertionError(f"未在预期窗口收到全部主题 {expected}，实际收到：{collected}")

                # 1. account 主题：创建交易单元，收到通知后立刻通过 GET /units 读到新单元。
                created_unit = s.call(
                    "POST", "units", {"name": "通知单元", "max_holdings": 1, "allocation": "equal_batch"}
                )
                assert "account" in await next_topics_until({"account"})
                assert any(u["unit_id"] == created_unit["unit_id"] for u in s.call("GET", "units")["items"])

                # 2. formulas 主题：保存自定义公式，收到通知后立刻通过 GET /formulas/{id} 读到新公式。
                formula_body = {
                    "formula_id": "notify_score",
                    "name": "通知测试公式",
                    "text": "值:1;",
                    "parameters": [],
                    "outputs": [{"name": "值", "kind": "number"}],
                }
                s.call("PUT", "formulas/notify_score", formula_body)
                assert "formulas" in await next_topics_until({"formulas"})
                assert s.call("GET", "formulas/notify_score")["name"] == "通知测试公式"

                # 3. workflows 主题：创建并保存工作流，收到通知后立刻通过 GET /workflows/{id} 读到已授权图。
                wid, rev = s.graph({"source": source("auction_long"), "buy": trade(base_unit)}, [("source", "buy")])
                assert "workflows" in await next_topics_until({"workflows"})
                assert s.call("GET", f"workflows/{wid}")["authorized"] is True

                # 4. runs + plans 主题：执行工作流产出计划，收到通知后立刻通过 GET /pending 读到轮次与待确认计划。
                run_id = s.run(wid, rev)
                assert {"runs", "plans"} <= await next_topics_until({"runs", "plans"})
                pending = s.call("GET", "pending")
                assert any(r["run_id"] == run_id for r in pending["recent_runs"])
                assert len(pending["pending_plans"]) == 1
                plan_id = pending["pending_plans"][0]["plan_id"]

                # 5. orders + plans + account 主题：确认计划生成原单与预占，收到通知后立刻从 HTTP 读到新状态。
                order = s.call("POST", f"plans/{plan_id}/confirm")
                assert {"orders", "plans", "account"} <= await next_topics_until({"orders", "plans", "account"})
                assert s.call("GET", f"orders/{order['order_id']}")["plan_id"] == plan_id
                assert s.call("GET", f"plans/{plan_id}")["status"] == "submitted"
                assert Decimal(s.call("GET", "account/resources")["available_cash"]) < Decimal(60000)

                # 6. status 主题：刷新服务状态，收到通知后立刻通过 GET /status 读到服务状态列表。
                s.call("POST", "status/refresh")
                assert "status" in await next_topics_until({"status"})
                assert s.call("GET", "status")
            finally:
                await stream.aclose()

        asyncio.run(verify_all_topics())


def test_noop_writes_full_rollbacks_and_savepoint_rollbacks_emit_zero_notifications(tmp_path: Path) -> None:
    """
    验证无变化写入、整体事务回滚与 SAVEPOINT 局部回滚均不会通过公开通知流发出虚假变更通知。
    """
    scene = Scene(tmp_path / "notify_silence")
    scene.auction_codes = ["000001"]
    feed = ChangeFeed()
    with _open_quiet_scene(scene, change_feed=feed) as s:
        app = cast(FastAPI, s.http.app)
        unit = s.setup_unit("静默通知单元", 6000)
        fee_rule = s.call("GET", "account/fee-rule")
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])

        # 先准备一条已取消计划（测试重复取消无变化）以及一条已完全成交核清的原单（测试 SAVEPOINT 回滚）。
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
            stream = feed.stream(heartbeat_seconds=0.15)
            try:
                assert await anext(stream) == ": connected\n\n"

                async def assert_silent() -> None:
                    frame = await asyncio.wait_for(anext(stream), timeout=2)
                    assert frame == ": heartbeat\n\n", f"不应发出虚假变更通知，实际收到：{frame!r}"

                # 1. 无变化写入：重复保存相同费用规则、重复取消已取消计划、无到期项时查询 pending。
                assert s.call("PUT", "account/fee-rule", fee_rule) == fee_rule
                assert s.call("POST", f"plans/{cancelled_id}/cancel")["status"] == "invalid"
                assert s.call("GET", "pending")["pending_plans"] == []
                await assert_silent()

                # 2. 整体回滚：超额转回单元现金（409）与向已核清原单提交冲突手工证据（422）。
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

                # 3. SAVEPOINT 局部回滚：已核清原单在采集观察中收到冲突成交证据，回滚 terminal_observation 保存点。
                conflicting_collection_evidence = OrderEvidence(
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


def test_pending_overview_exposes_authorized_plans_unknown_and_evidence_orders(tmp_path: Path) -> None:
    """
    验证待处理聚合通过执行业务查询接口完整返回已授权待发计划、发送结果未知原单与待补证据原单，并与原单汇总计数一致。
    """
    scene = Scene(tmp_path / "pending_queues")
    scene.auction_codes = ["000001"]
    fail_send = False
    orig_send = scene.window.send

    def controlled_send(request, context):
        if fail_send:
            orig_send(request, context)
            raise TimeoutError("回报超时")
        return orig_send(request, context)

    scene.window.send = controlled_send  # type: ignore[method-assign]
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

        # 1. 构造跟踪中且发送结果未知（tracking + possibly_sent）的原单，验证 unknown_orders 与 order_summary.possibly_sent。
        s.run(wid_a, rev_a)
        (plan_a,) = s.call("GET", f"plans?unit_id={unit_a}&status=pending")["items"]
        tracking_order = s.call("POST", f"plans/{plan_a['plan_id']}/confirm")
        assert tracking_order["reconciliation"] == "tracking"
        with app.state.execution.uow.write() as tx:
            saved_order = exec_store.get_order(tx, tracking_order["order_id"])
            exec_store.save_order(tx, replace(saved_order, send_state="possibly_sent"))

        # 2. 发送回报超时，原单进入 needs_evidence，应出现在 evidence_orders 与 order_summary.needs_evidence。
        fail_send = True
        s.run(wid_b, rev_b)
        (plan_b,) = s.call("GET", f"plans?unit_id={unit_b}&status=pending")["items"]
        evidence_order = s.call("POST", f"plans/{plan_b['plan_id']}/confirm")
        assert evidence_order["reconciliation"] == "needs_evidence"

        # 3. 构造两条不同截止时间的已授权待发计划，验证 authorized_plans 按 deadline 升序返回。
        app.state.execution.notify_authorized_plans = None
        s.clock.at += timedelta(seconds=1)
        s.run(wid_c1, rev_c1)
        s.clock.at += timedelta(seconds=3)
        s.run(wid_c2, rev_c2)

        overview = s.call("GET", "pending")
        summary = s.call("GET", "orders/summary")
        assert [o["order_id"] for o in overview["unknown_orders"]] == [tracking_order["order_id"]]
        assert [o["order_id"] for o in overview["evidence_orders"]] == [evidence_order["order_id"]]
        assert (summary["tracking"], summary["needs_evidence"], summary["possibly_sent"]) == (1, 1, 1)
        assert len(overview["authorized_plans"]) == 2
        assert overview["authorized_plans"][0]["deadline"] < overview["authorized_plans"][1]["deadline"]
