"""
工作台离线主线。只在 HTTP、SDK 原生响应、窗口控件和时钟边界替换外部世界。
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace as Row
from unittest.mock import Mock
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app.host import _schema, open_workbench
from execution_rules.store import PLANS
from management.workbench_events import ChangeFeed
from storage.workbench import WorkbenchDatabase
from storage.workbench_settings import Settings
from tests.terminal_fake import Control, OfflinePlugin, fill_fact, order_fact, position_fact
from tests.test_workbench_data import payload
from tests.test_workbench_execution import Clock

BASE = "http://127.0.0.1:9001"


class Window(Control):
    def send(self, request, context):
        self.contract = f"{len(self.commands) + 1:04d}"
        return super().send(request, context)


class Scene:
    def __init__(self, path):
        self.path = path
        self.clock = Clock()
        self.window = Window(self.clock)
        window = self.window

        class ScenePlugin(OfflinePlugin):
            def __init__(self, config, clock):
                super().__init__(config, clock, control=window)

        self.plugin = ScenePlugin
        self.auction_codes = ["000001", "000002", "000001"]
        self.pending = set()
        self.requests = []
        self.sdk = Mock()

        def record(code, **kw):
            return Row(code=code[-6:], exchange="sz", market_id=0, **kw)

        codes = ["000001", "000002"]
        directory = [record(c, name="普通股", category="a_share") for c in codes]
        self.sdk.codes.list.side_effect = lambda market, start=0, limit=1600: [] if start else directory
        self.sdk.quotes.legacy.side_effect = lambda symbols: [record(symbols[0], trading_status_raw=0)]
        self.sdk.quotes.get_snapshots.side_effect = lambda symbols: [
            record(symbols[0], last_price=9 + int(symbols[0][-1]), pre_close_price=10, open_price=10)
        ]
        self.sdk.quotes.get_depth.side_effect = lambda symbols: Row(
            records=[record(symbols[0], buy_levels=[], sell_levels=[])]
        )
        self.sdk.limits.special.return_value = Row(
            start_index=0, count=2, records=[record(c, limit_up_price=11, limit_down_price=9) for c in codes]
        )
        settings = Settings(WorkbenchDatabase.initialize(path, _schema))
        settings.update("gushi", "secret", "offline", "source", "credential")
        settings.update("xiadan", "endpoint", str(path.parent / "xiadan.exe"), "terminal", "configure")
        settings.update("xiadan", "secret", "test", "account", "credential")

    def source(self, request):
        key = request.url.params["strategy"]
        self.requests.append(key)
        if key in self.pending:
            return httpx.Response(404, json={"ok": False, "error": {"code": "no_data"}})
        result = payload(self.auction_codes if key == "auction_long" else ["000002"])
        result["data"]["strategy"]["key"] = key
        return httpx.Response(200, json=result)

    @contextmanager
    def open(self, path=None, *, change_feed: ChangeFeed | None = None):
        with (
            open_workbench(
                path or self.path,
                port=9001,
                clock=self.clock,
                transport=httpx.MockTransport(self.source),
                client=self.sdk,
                terminal_plugins=(self.plugin,),
                change_feed=change_feed,
            ) as app,
            TestClient(
                app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE}
            ) as http,
        ):
            self.http = http
            yield self

    def call(self, method, path, body=None):
        response = self.http.request(
            method, path, headers={"Idempotency-Key": uuid4().hex}, **({"json": body} if body is not None else {})
        )
        assert response.is_success, (method, path, response.text)
        return response.json()

    def setup_unit(self, name, cash, lots=()):
        self.call(
            "PUT",
            "account/fee-rule",
            {"commission_rate": "0.001", "minimum_commission": "5", "buy_tax_rate": "0", "sell_tax_rate": "0.001"},
        )
        unit = self.call("POST", "units", {"name": name, "max_holdings": 2, "allocation": "equal_batch"})["unit_id"]
        account = self.call("POST", "account/refresh")
        aid = self.call(
            "POST",
            "allocations",
            {"unit_id": unit, "cash": cash, "account_snapshot_id": account["account_snapshot_id"], "lots": lots},
        )["allocation_id"]
        self.call("POST", f"allocations/{aid}/confirm")
        return unit

    def graph(self, nodes, edges):
        w = self.call("POST", "workflows", {"name": "离线图"})
        path = "workflows/" + w["workflow_id"]
        graph_nodes = [{"node_id": k, "x": 0, "y": 0, "enabled": True, "config": v} for k, v in nodes.items()]
        graph_nodes.append(
            {
                "node_id": "__trigger",
                "x": -200,
                "y": 0,
                "enabled": True,
                "config": {"kind": "trigger", "trigger_id": "entry", "name": "离线入口"},
            }
        )
        starts = [key for key, config in nodes.items() if config["kind"] in ("source", "positions")]
        graph_edges = [
            {"edge_id": str(i), "source_node_id": a, "target_node_id": b, "kind": "data"}
            for i, (a, b) in enumerate(edges)
        ] + [
            {
                "edge_id": f"launch-{key}",
                "source_node_id": "__trigger",
                "target_node_id": key,
                "kind": "launch",
            }
            for key in starts
        ]
        graph = {
            "nodes": graph_nodes,
            "edges": graph_edges,
        }
        rev = self.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        self.call("POST", path + "/resume")
        self.call("POST", path + "/triggers/entry/resume")
        self.call("PUT", path + "/authorization", {"authorized": True})
        return w["workflow_id"], rev["revision_id"]

    def run(self, w, rev, wait=True):
        rid = self.call("POST", f"workflows/{w}/runs", {"revision_id": rev, "trigger_id": "entry"})["run_id"]
        if wait:
            self.wait_run(rid)
        return rid

    def wait_run(self, rid: str, expected_status: str = "succeeded") -> None:
        """
        等待后台轮次时按真实耗时推进模拟钟，使来源重试可达；其他步骤仍由场景显式控时。
        """
        previous = monotonic()
        end = previous + 5
        while (r := self.call("GET", f"runs/{rid}"))["status"] == "running" and monotonic() < end:
            sleep(0.015)
            current = monotonic()
            self.clock.at += timedelta(seconds=current - previous)
            previous = current
        assert r["status"] == expected_status, (r, self.call("GET", f"runs/{rid}/results"))

    def formula(self, text):
        self.call(
            "PUT",
            "formulas/value",
            {
                "formula_id": "value",
                "name": "测试值",
                "text": "值:" + text + ";",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
            },
        )
        return {
            "formula_id": "value",
            "outputs": ["值"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
        }


def source(key):
    return {"kind": "source", "strategy_id": key}


def take(count=10):
    return {"kind": "take", "count": count}


def trade(unit=None, priority=0, confirmation="manual"):
    rule = {"priority": priority, "confirmation": confirmation, "pricing": {"mode": "fixed", "price": "10"}}
    return {"kind": "buy", "unit_id": unit, "rule": rule} if unit else {"kind": "sell", "rule": rule}


def test_manual_entries_run_independently_and_isolate_source_waits(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.pending.add("auction_long")
    with scene.open() as s:
        unit = s.setup_unit("共享起点", 6000)
        created = s.call("POST", "workflows", {"name": "双入口图"})
        path = "workflows/" + created["workflow_id"]
        nodes = {
            "trigger-a": {"kind": "trigger", "trigger_id": "entry-a", "name": "甲入口"},
            "trigger-b": {"kind": "trigger", "trigger_id": "entry-b", "name": "乙入口"},
            "shared": {"kind": "positions", "unit_ids": [unit]},
            "pending": source("auction_long"),
            "fast": source("morning_star"),
            "take-shared-a": take(),
            "take-shared-b": take(),
            "take-pending": take(),
            "take-fast": take(),
            "isolated": source("auction_long"),
        }
        pairs = [
            ("trigger-a", "shared", "launch"),
            ("trigger-a", "pending", "launch"),
            ("trigger-b", "shared", "launch"),
            ("trigger-b", "fast", "launch"),
            ("shared", "take-shared-a", "data"),
            ("shared", "take-shared-b", "data"),
            ("pending", "take-pending", "data"),
            ("fast", "take-fast", "data"),
        ]
        graph = {
            "nodes": [
                {"node_id": node_id, "x": 0, "y": 0, "enabled": True, "config": config}
                for node_id, config in nodes.items()
            ],
            "edges": [
                {"edge_id": f"edge-{i}", "source_node_id": a, "target_node_id": b, "kind": kind}
                for i, (a, b, kind) in enumerate(pairs)
            ],
        }
        saved = s.call(
            "POST",
            path + "/revisions",
            {"expected_revision_id": created["revision_id"], "graph": graph},
        )
        s.call("POST", path + "/resume")
        s.call("POST", path + "/triggers/entry-a/resume")
        s.call("POST", path + "/triggers/entry-b/resume")

        bad_graph = {
            "nodes": [
                {
                    "node_id": "bad-trigger",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "trigger_id": "bad", "name": "错误入口"},
                },
                {
                    "node_id": "bad-source",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": source("morning_star"),
                },
                {"node_id": "bad-take", "x": 0, "y": 0, "enabled": True, "config": take()},
            ],
            "edges": [
                {
                    "edge_id": "bad-launch",
                    "source_node_id": "bad-trigger",
                    "target_node_id": "bad-source",
                    "kind": "launch",
                }
            ],
        }
        rejected = s.http.post(
            path + "/revisions",
            headers={"Idempotency-Key": "bad-save"},
            json={"expected_revision_id": saved["revision_id"], "graph": bad_graph},
        )
        assert rejected.status_code == 422
        assert (rejected.json()["code"], rejected.json()["node_id"]) == ("invalid", "bad-take"), rejected.json()
        assert s.call("GET", path)["revision_id"] == saved["revision_id"]

        first = s.http.post(
            path + "/runs",
            headers={"Idempotency-Key": "manual-a"},
            json={"revision_id": saved["revision_id"], "trigger_id": "entry-a"},
        )
        assert first.status_code == 200
        retried = s.http.post(
            path + "/runs",
            headers={"Idempotency-Key": "manual-a"},
            json={"revision_id": saved["revision_id"], "trigger_id": "entry-a"},
        )
        assert retried.json() == first.json()

        second = s.http.post(
            path + "/runs",
            headers={"Idempotency-Key": "manual-b"},
            json={"revision_id": saved["revision_id"], "trigger_id": "entry-b"},
        )
        assert second.status_code == 200
        first_run, second_run = first.json(), second.json()
        assert first_run["run_id"] != second_run["run_id"]
        assert {"trigger-a", "shared", "pending", "take-shared-a", "take-pending"} <= set(first_run["scope_node_ids"])
        assert {"trigger-b", "shared", "fast", "take-shared-b", "take-fast"} <= set(second_run["scope_node_ids"])
        assert "pending" not in second_run["scope_node_ids"]

        s.wait_run(second_run["run_id"])
        assert s.call("GET", "runs/" + first_run["run_id"])["status"] == "running"
        busy = s.http.post(
            path + "/runs",
            headers={"Idempotency-Key": "manual-a-busy"},
            json={"revision_id": saved["revision_id"], "trigger_id": "entry-a"},
        )
        assert busy.status_code == 409
        assert (busy.json()["trigger_id"], busy.json()["current_run_id"]) == ("entry-a", first_run["run_id"])

        first_results = s.call("GET", f"runs/{first_run['run_id']}/results")["items"]
        second_results = s.call("GET", f"runs/{second_run['run_id']}/results")["items"]
        assert all(item["run_id"] == first_run["run_id"] for item in first_results)
        assert all(item["run_id"] == second_run["run_id"] for item in second_results)
        assert next(item for item in first_results if item["node_id"] == "isolated")["status"] == "not_participating"
        assert next(item for item in second_results if item["node_id"] == "isolated")["status"] == "not_participating"
        assert "isolated" not in scene.requests


def test_run_history_keeps_original_basis_after_entry_removal_and_reopen(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    requests_before_history: list[str]
    commands_before_history: list[str]
    with scene.open() as s:
        use = s.formula("DYNAINFO(7)")
        created = s.call("POST", "workflows", {"name": "历史图"})
        path = "workflows/" + created["workflow_id"]
        graph_a = {
            "nodes": [
                {
                    "node_id": "trigger-a",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "trigger_id": "entry-a", "name": "甲入口"},
                },
                {
                    "node_id": "trigger-b",
                    "x": 0,
                    "y": 100,
                    "enabled": True,
                    "config": {"kind": "trigger", "trigger_id": "entry-b", "name": "乙入口"},
                },
                {"node_id": "shared", "x": 100, "y": 50, "enabled": True, "config": source("auction_long")},
                {
                    "node_id": "filter-a",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "filter",
                        "conditions": [
                            {
                                "kind": "formula",
                                "use": use,
                                "comparisons": {"值": {"operator": "ge", "threshold": 10}},
                                "combine": "all",
                            }
                        ],
                        "combine": "all",
                    },
                },
                {
                    "node_id": "filter-b",
                    "x": 200,
                    "y": 100,
                    "enabled": True,
                    "config": {
                        "kind": "filter",
                        "conditions": [
                            {
                                "kind": "formula",
                                "use": use,
                                "comparisons": {"值": {"operator": "ge", "threshold": 10}},
                                "combine": "all",
                            }
                        ],
                        "combine": "all",
                    },
                },
                {"node_id": "unused", "x": 100, "y": 300, "enabled": True, "config": source("morning_star")},
            ],
            "edges": [
                {"edge_id": "launch-a", "source_node_id": "trigger-a", "target_node_id": "shared", "kind": "launch"},
                {"edge_id": "launch-b", "source_node_id": "trigger-b", "target_node_id": "shared", "kind": "launch"},
                {"edge_id": "data-a", "source_node_id": "shared", "target_node_id": "filter-a", "kind": "data"},
                {"edge_id": "data-b", "source_node_id": "shared", "target_node_id": "filter-b", "kind": "data"},
            ],
        }
        saved_a = s.call(
            "POST", path + "/revisions", {"expected_revision_id": created["revision_id"], "graph": graph_a}
        )
        stored_a = s.call("GET", path + "/revisions/" + saved_a["revision_id"])
        s.call("POST", path + "/resume")
        s.call("POST", path + "/triggers/entry-a/resume")
        s.call("POST", path + "/triggers/entry-b/resume")
        run_a = s.call("POST", path + "/runs", {"revision_id": saved_a["revision_id"], "trigger_id": "entry-a"})
        s.wait_run(run_a["run_id"])
        run_b = s.call("POST", path + "/runs", {"revision_id": saved_a["revision_id"], "trigger_id": "entry-b"})
        s.wait_run(run_b["run_id"])

        results_a = s.call("GET", f"runs/{run_a['run_id']}/results?offset=0&limit=2")
        results_b = s.call("GET", f"runs/{run_b['run_id']}/results?offset=0&limit=20")
        assert results_a["total"] == 4 and len(results_a["items"]) == 2
        state_a = {item["node_id"]: item for item in results_a["items"]}
        remaining_a = s.call("GET", f"runs/{run_a['run_id']}/results?offset=2&limit=2")["items"]
        state_a.update({item["node_id"]: item for item in remaining_a})
        state_b = {item["node_id"]: item for item in results_b["items"]}
        assert state_a["unused"]["status"] == "not_participating"
        assert state_b["unused"]["status"] == "not_participating"
        assert state_a["shared"]["result_id"] != state_b["shared"]["result_id"]
        assert state_a["shared"]["run_id"] == run_a["run_id"]
        assert state_b["shared"]["run_id"] == run_b["run_id"]
        snapshot_id = state_a["filter-a"]["snapshot_ids"][0]
        original_snapshot = s.call("GET", "snapshots/" + snapshot_id)
        assert original_snapshot["run_id"] == run_a["run_id"]

        # 保存新草稿并删除甲入口；旧轮仍指向保存时的整图修订和公式快照。
        graph_b = {
            "nodes": [
                {
                    "node_id": "trigger-b",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "trigger_id": "entry-b", "name": "乙入口"},
                },
                {"node_id": "draft", "x": 100, "y": 0, "enabled": True, "config": source("morning_star")},
            ],
            "edges": [
                {"edge_id": "launch-b", "source_node_id": "trigger-b", "target_node_id": "draft", "kind": "launch"},
            ],
        }
        saved_b = s.call(
            "POST", path + "/revisions", {"expected_revision_id": saved_a["revision_id"], "graph": graph_b}
        )
        s.call(
            "PUT",
            "formulas/value",
            {
                "formula_id": "value",
                "name": "测试值",
                "text": "值:CONST(1);",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
            },
        )
        assert s.call("GET", "snapshots/" + snapshot_id) == original_snapshot

        listed = s.call("GET", path + "/runs")["items"]
        assert {item["run_id"]: item["revision_id"] for item in listed} == {
            run_a["run_id"]: saved_a["revision_id"],
            run_b["run_id"]: saved_a["revision_id"],
        }
        historical = s.call("GET", path + "/revisions/" + saved_a["revision_id"])
        trigger_names = {
            node["config"]["trigger_id"]: node["config"]["name"]
            for node in historical["graph"]["nodes"]
            if node["config"]["kind"] == "trigger"
        }
        assert trigger_names == {"entry-a": "甲入口", "entry-b": "乙入口"}
        current = s.call("GET", path)
        assert current["revision_id"] == saved_b["revision_id"]
        assert [item["trigger_id"] for item in current["triggers"]] == ["entry-b"]
        requests_before_history = scene.requests.copy()
        commands_before_history = scene.window.commands.copy()

    # 重开真实宿主后，历史轮次、原修订、结果和公式依据仍从 SQLite 恢复。
    with scene.open() as reopened:
        run = reopened.call("GET", "runs/" + run_a["run_id"])
        revision = reopened.call("GET", f"workflows/{run['workflow_id']}/revisions/{run['revision_id']}")
        results = reopened.call("GET", f"runs/{run['run_id']}/results?offset=0&limit=20")
        filter_result = next(item for item in results["items"] if item["node_id"] == "filter-a")
        members = reopened.call("GET", f"results/{filter_result['result_id']}/members?offset=0&limit=1")
        assert run["revision_id"] == revision["revision_id"] == saved_a["revision_id"]
        assert run["trigger_id"] == "entry-a"
        assert revision == stored_a
        assert members["total"] == filter_result["total"] == 2 and len(members["items"]) == 1
        assert reopened.call("GET", "snapshots/" + snapshot_id) == original_snapshot
        assert reopened.requests == requests_before_history
        assert reopened.window.commands == commands_before_history

        # 原修订损坏必须作为明确错误返回，不能让调用方改用当前草稿。
        db = WorkbenchDatabase.open(scene.path)
        with db.write() as tx:
            tx.execute(
                "UPDATE wf_revisions SET data=? WHERE id=?",
                ('{"workflow_id":"broken","revision_id":"broken","graph":{}}', saved_a["revision_id"]),
            )
        unavailable = reopened.http.get(f"workflows/{run['workflow_id']}/revisions/{saved_a['revision_id']}")
        assert unavailable.status_code == 422
        assert unavailable.json()["code"] == "unsupported"
        assert unavailable.json()["message"] == "已保存的工作流数据格式不受支持；原数据保持不变"


def test_background_plan_expiry_notifies_without_a_plan_request(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    db = WorkbenchDatabase.open(scene.path)
    feed = ChangeFeed()
    with scene.open(change_feed=feed) as s:
        unit = s.setup_unit("到期测试", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.run(wid, rev)
        with db.read() as tx:
            plans = PLANS.select(tx, status="pending")
        assert plans

        async def observe_expiry() -> None:
            stream = feed.stream()
            try:
                assert await anext(stream) == ": connected\n\n"
                s.clock.at = max(plan.deadline for plan in plans)
                change = await asyncio.wait_for(anext(stream), timeout=3)
                assert change == 'event: change\ndata: ["plans"]\n\n'
                with db.read() as tx:
                    for plan in plans:
                        saved = PLANS.get(tx, plan.plan_id)
                        assert (saved.status, saved.reason) == ("invalid", "固定计划已过期")
                assert not s.window.commands
            finally:
                await stream.aclose()

        asyncio.run(observe_expiry())


def test_cancel_plan_is_idempotent_keeps_history_and_unblocks_a_later_round(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("取消测试", 6000)
        graph = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        first_run = s.run(*graph)
        first_batch = s.call("GET", f"batches?run_id={first_run}")["items"][0]
        initial = s.call("GET", "plans?batch_id=" + first_batch["batch_id"])["items"]
        assert len(initial) == 2
        first = initial[0]
        other = initial[1]

        blocked_run = s.run(*graph)
        assert s.call("GET", f"batches?run_id={blocked_run}")["total"] == 1
        assert s.call("GET", "plans")["total"] == 2

        headers = {"Idempotency-Key": "cancel-plan-once"}
        cancelled = s.http.post(f"plans/{first['plan_id']}/cancel", headers=headers)
        assert cancelled.status_code == 200
        result = cancelled.json()
        assert result == {
            "plan_id": first["plan_id"],
            "outcome": "cancelled",
            "order_id": None,
            "reason": "用户已取消计划",
        }
        assert s.http.post(f"plans/{first['plan_id']}/cancel", headers=headers).json() == result
        repeated = s.http.post(f"plans/{first['plan_id']}/cancel", headers={"Idempotency-Key": "cancel-plan-twice"})
        assert repeated.status_code == 200
        assert repeated.json()["outcome"] == "already_cancelled"
        assert repeated.json()["order_id"] is None

        saved = s.call("GET", "plans/" + first["plan_id"])
        assert (saved["status"], saved["reason"]) == ("invalid", "用户已取消计划")
        assert s.call("GET", "plans/" + other["plan_id"])["status"] == "pending"
        later_run = s.run(*graph)
        later_batch = s.call("GET", f"batches?run_id={later_run}")["items"][0]
        (later,) = s.call("GET", "plans?batch_id=" + later_batch["batch_id"])["items"]
        assert later["plan_id"] != first["plan_id"] and later["status"] == "pending"
        assert (later["position"], later["side"]) == (first["position"], first["side"])
        assert s.call("GET", "plans")["total"] == 3
        assert not s.window.commands


def test_unauthorized_trade_round_records_why_no_plan_was_created(tmp_path: Path):
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("候选单元", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.call("PUT", f"workflows/{wid}/authorization", {"authorized": False})

        rid = s.run(wid, rev)
        result = next(r for r in s.call("GET", f"runs/{rid}/results")["items"] if r["node_id"] == "buy")
        assert (result["status"], result["total"], result["problem"]) == ("succeeded", 2, None)
        assert result["submission_problem"]["code"] == "unauthorized"
        assert s.call("GET", f"results/{result['result_id']}/members")["total"] == 2
        assert s.call("GET", f"batches?run_id={rid}")["total"] == 0
        assert not s.window.commands
        s.call("PUT", f"workflows/{wid}/authorization", {"authorized": True})
        states = s.call("GET", f"runs/{rid}/results")["items"]
        assert next(r for r in states if r["node_id"] == "buy")["submission_problem"] == result["submission_problem"]


def test_http_rounds_keep_existing_plan_and_expose_cross_unit_reverse_blocker(tmp_path: Path):
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (position_fact("000001", "SZ", "500", "500"),)
    with scene.open() as s:
        buy_unit = s.setup_unit("买入单元", 30000)
        sell_unit = s.setup_unit(
            "卖出单元",
            1,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 500,
                    "amount": "5000",
                    "fee": "0",
                    "bought": "2026-11-18",
                }
            ],
        )
        first, first_rev = s.graph(
            {"source": source("auction_long"), "buy": trade(buy_unit)},
            [("source", "buy")],
        )
        first_run = s.run(first, first_rev)
        (first_batch,) = s.call("GET", f"batches?run_id={first_run}")["items"]
        first_plans = s.call("GET", f"plans?batch_id={first_batch['batch_id']}")["items"]
        assert first_plans and all(p["status"] == "pending" for p in first_plans)
        original = next(p for p in first_plans if p["position"]["security"]["code"] == "000001")

        second, second_rev = s.graph(
            {"positions": {"kind": "positions", "unit_ids": [sell_unit]}, "sell": trade()},
            [("positions", "sell")],
        )
        second_run = s.run(second, second_rev)
        (second_batch,) = s.call("GET", f"batches?run_id={second_run}")["items"]
        assert s.call("GET", f"plans?batch_id={second_batch['batch_id']}")["total"] == 0
        decisions = s.call("GET", f"batches/{second_batch['batch_id']}/decisions")
        (decision,) = decisions
        assert decision["reason"] == "已有反向计划"
        assert decision["problem_code"] == "blocked"
        assert decision["blocker"] == {"kind": "plan", "id": original["plan_id"]}
        assert decision["plan_id"] is None
        assert s.call("GET", f"plans/{original['plan_id']}") == original

        unit = s.call("GET", f"units/{buy_unit}")
        plan_amount = Decimal(original["limit_price"]) * original["shares"]
        assert plan_amount > 0
        assert Decimal(unit["reserved_cash"]) == 0
        assert Decimal(unit["cash"]) - Decimal(unit["reserved_cash"]) >= plan_amount


def test_reconciliation_status_uses_last_successful_collection_time(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        collected_at = scene.clock.now()
        s.call("POST", "terminal/connect")
        scene.clock.at += timedelta(seconds=1)
        status = next(v for v in s.call("GET", "status") if v["service"] == "reconciliation")
        assert status["state"] == "available" and status["reason"] is None
        assert datetime.fromisoformat(status["checked_at"]) == collected_at


def test_two_sources_to_ranked_fixed_plan_and_original(tmp_path: Path):
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("候选单元", 6000)
        use = s.formula("DYNAINFO(7)")
        nodes = {
            "a": source("auction_long"),
            "b": source("morning_star"),
            "union": {"kind": "set", "operation": "union", "primary_node_id": None},
            "filter": {
                "kind": "filter",
                "conditions": [
                    {
                        "kind": "formula",
                        "use": use,
                        "comparisons": {"值": {"operator": "ge", "threshold": 10}},
                        "combine": "all",
                    }
                ],
                "combine": "all",
            },
            "sort": {
                "kind": "sort",
                "method": "single",
                "terms": [{"use": use, "direction": "descending", "weight": 1}],
            },
            "take": {"kind": "take", "count": 1},
            "manual": trade(unit),
            "auto": trade(unit, 2, "auto"),
        }
        wid, rev = s.graph(
            nodes,
            [
                ("a", "union"),
                ("b", "union"),
                ("union", "filter"),
                ("filter", "sort"),
                ("sort", "take"),
                ("take", "manual"),
                ("take", "auto"),
            ],
        )
        rid = s.run(wid, rev)
        states = {v["node_id"]: v for v in s.call("GET", f"runs/{rid}/results")["items"]}
        ranked = s.call("GET", "results/" + states["sort"]["result_id"] + "/members")["items"]
        assert [(v["subject"]["code"], v["rank"], v["score"]) for v in ranked] == [("000002", 1, 11), ("000001", 2, 10)]
        assert set(ranked[0]["source_ids"]) == {"auction_long", "morning_star"}
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", "plans?batch_id=" + batch["batch_id"])["items"]
        assert plan["main_node_id"] == "manual" and len(plan["intent_ids"]) == 2
        assert (plan["status"], Decimal(plan["limit_price"]), plan["shares"], Decimal(plan["estimated_fee"])) == (
            "pending",
            10,
            500,
            5,
        )
        observed = s.call("POST", "status/refresh")
        assert all(
            v["state"] == "available" and v["checked_at"]
            for v in observed
            if v["service"] in {"gushi", "eltdx", "terminal"}
        )
        assert not s.window.commands
        order = s.call("POST", "plans/" + plan["plan_id"] + "/confirm")
        assert s.window.commands == ["buy 000002 10.00 500 -notip"] and order["plan_id"] == plan["plan_id"]


def test_two_units_sell_partial_duplicate_and_late_fill(tmp_path: Path):
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        s.window.holdings = (position_fact("000001", "SZ", "500", "500"),)

        def lot(n, amount, day):
            return [
                {"security": {"market": "SZ", "code": "000001"}, "shares": n, "amount": amount, "fee": 0, "bought": day}
            ]

        a = s.setup_unit("甲", 0, lot(300, 2400, "2026-11-18"))
        b = s.setup_unit("乙", 0, lot(200, 2200, "2026-11-19"))
        use = s.formula("持仓成本价+持有交易日数")
        wid, rev = s.graph(
            {
                "positions": {"kind": "positions", "unit_ids": [a, b]},
                "sort": {
                    "kind": "sort",
                    "method": "single",
                    "terms": [{"use": use, "direction": "ascending", "weight": 1}],
                },
                "sell": trade(),
            },
            [("positions", "sort"), ("sort", "sell")],
        )
        rid = s.run(wid, rev)
        state = next(v for v in s.call("GET", f"runs/{rid}/results")["items"] if v["node_id"] == "sort")
        members = s.call("GET", "results/" + state["result_id"] + "/members")["items"]
        assert [(v["subject"]["unit_id"], v["score"]) for v in members] == [(a, 10), (b, 12)]
        plans = {v["position"]["unit_id"]: v for v in s.call("GET", "plans")["items"]}
        assert (plans[a]["shares"], plans[b]["shares"]) == (300, 200)
        order = s.call("POST", "plans/" + plans[a]["plan_id"] + "/confirm")
        oid = "orders/" + order["order_id"]
        assert s.window.commands == ["sell 000001 10.00 300 -notip"]
        s.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "卖出",
                "0001",
                "20261120",
                quantity="300",
                filled="100",
                price="10.00",
                status="已报",
                cancelled="0",
                amount="1000",
            ),
        )
        s.window.fills += (
            fill_fact(
                "000001",
                "SZ",
                "卖出",
                "0001",
                "20261120",
                filled_day="20261120",
                identity="f1",
                quantity="100",
                amount="1000",
            ),
        )
        for _ in range(2):
            assert s.call("POST", oid + "/query")["filled_shares"] == 100
        assert Decimal(s.call("GET", "units/" + a)["cash"]) == 994
        assert s.call("POST", oid + "/cancel")["cancel_state"] == "requested"
        s.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "卖出",
                "0001",
                "20261120",
                quantity="300",
                filled="200",
                price="10.00",
                status="已撤",
                cancelled="100",
                amount="2000",
            ),
        )
        assert s.call("POST", oid + "/query")["reconciliation"] == "needs_evidence"
        s.window.fills += (
            fill_fact(
                "000001",
                "SZ",
                "卖出",
                "0001",
                "20261120",
                filled_day="20261120",
                identity="f2",
                quantity="100",
                amount="1000",
            ),
        )
        final = s.call("POST", oid + "/query")
        assert final["reconciliation"] == "reconciled" and Decimal(final["calculated_fee"]) == 7
        assert s.call("GET", oid + "/fills")["total"] == 2
        assert Decimal(s.call("GET", "units/" + a)["cash"]) == 1993
        positions = {v["position"]["unit_id"]: v for v in s.call("GET", "positions")["items"]}
        assert [
            (positions[u]["shares"], positions[u]["reserved_shares"], Decimal(positions[u]["cost_price"]))
            for u in (a, b)
        ] == [(100, 0, 8), (200, 0, 11)]


def test_conflicting_fill_api_returns_invalid_without_changing_assets(tmp_path: Path) -> None:
    """
    保留一条 HTTP 冲突映射和回滚接线检查；金额及顺序组合在服务层验证。
    """
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        s.auction_codes = ["000001"]
        unit = s.setup_unit("买方", 2005)
        nodes = {"input": source("auction_long"), "trade": trade(unit)}
        s.run(*s.graph(nodes, [("input", "trade")]))
        (plan,) = s.call("GET", "plans")["items"]
        assert plan["shares"] == 200 and Decimal(plan["limit_price"]) == 10
        oid = s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"]
        path = f"orders/{oid}"
        fill = {
            "order_id": oid,
            "external_order_id": "0001",
            "trading_date": "2026-11-20",
            "fill_id": "F1",
            "shares": 50,
            "amount": 450,
        }
        detail = {
            "order_id": oid,
            "external_order_id": "0001",
            "trading_date": "2026-11-20",
            "evidence_id": "detail",
            "observed_at": s.clock.now().isoformat(),
            "source_reference": "逐笔凭证",
            "fact": "accepted",
            "cumulative_shares": None,
            "cancelled_shares": None,
            "fills": [fill],
        }
        final_row = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                "0001",
                "20261120",
                quantity=200,
                filled=200,
                price=10,
                status="已成",
                cancelled=0,
                amount=2000,
            ),
        )

        def state():
            return (
                s.call("GET", path),
                s.call("GET", f"units/{unit}"),
                [s.call("GET", key)["items"] for key in ("lots", "positions", "reservations", path + "/fills")],
            )

        s.window.orders += final_row
        observed = s.call("POST", path + "/query")
        assert (observed["reconciliation"], observed["filled_shares"]) == ("needs_evidence", 0)
        before = state()
        response = s.http.post(f"{path}/evidence", headers={"Idempotency-Key": "conflict"}, json=detail)
        assert response.status_code == 422 and response.json()["code"] == "invalid"
        assert state() == before


def test_waiting_graph_does_not_block_competing_plans_and_restart_only_queries_original(tmp_path: Path):
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("共享", 6000)
        s.pending.add("morning_star")
        waiting = s.graph({"src": source("morning_star"), "buy": trade(unit)}, [("src", "buy")])
        ready = s.graph(
            {"a": source("auction_long"), "take": {"kind": "take", "count": 1}, "buy": trade(unit)},
            [("a", "take"), ("take", "buy")],
        )
        expired = s.run(*waiting, wait=False)
        s.clock.at += timedelta(seconds=301)
        s.wait_run(expired, "timed_out")
        assert not s.window.commands
        observing = s.run(*waiting, wait=False)
        first = s.run(*ready)
        assert s.call("GET", f"runs/{observing}")["status"] == "running"
        s.pending.clear()
        s.clock.at += timedelta(seconds=10)
        s.wait_run(observing)
        plans = s.call("GET", "plans")["items"]
        assert len(plans) == 2
        s.pending.add("half_past_ten")
        restart_wait = s.graph({"src": source("half_past_ten")}, [])
        wrun = s.run(*restart_wait, wait=False)

        def confirm(plan):
            return s.http.post("plans/" + plan["plan_id"] + "/confirm", headers={"Idempotency-Key": "race"})

        # 在隔离库强制真实 SQLite 写入失败，只通过 API 与窗口记录观察回滚结果。
        db = WorkbenchDatabase.open(s.path)
        with db.write() as tx:
            tx.execute(
                "CREATE TRIGGER reject_reservation AFTER INSERT ON wb_reservation BEGIN SELECT RAISE(ABORT,'offline failure'); END"
            )
        failed = confirm(plans[0])
        assert failed.status_code == 503 and failed.json()["code"] == "commit_unknown"
        assert not s.window.commands and s.call("GET", "orders")["total"] == s.call("GET", "reservations")["total"] == 0
        with db.write() as tx:
            tx.execute("DROP TRIGGER reject_reservation")
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(confirm, plans))
        assert sorted(r.status_code for r in responses) == [200, 409]
        order = next(r.json() for r in responses if r.is_success)
        oid = order["order_id"]
        loser = next(p["plan_id"] for p in plans if p["plan_id"] != order["plan_id"])
        assert len(s.window.commands) == 1
        original = s.call("GET", f"reservations?order_id={oid}")["items"]
        assert Decimal(original[0]["cash"]) == 5005
        with WorkbenchDatabase.open(scene.path).read() as tx:
            publications = tx.execute(
                "SELECT * FROM source_publications ORDER BY context,trading_date,strategy"
            ).fetchall()
        assert publications
        saved = s.call("POST", "backups")["backup_id"]
        copy = tmp_path / "restored"
        s.call("POST", f"backups/{saved}/restore", {"directory": str(copy)})
        assert s.call("GET", f"runs/{wrun}")["status"] == "running"
        s.call("POST", f"workflows/{ready[0]}/pause")
        s.call("PUT", f"workflows/{ready[0]}/authorization", {"authorized": False})
        assert s.call("GET", f"reservations?order_id={oid}")["items"] == original
    for directory in [copy, scene.path]:
        with scene.open(directory) as s:
            with WorkbenchDatabase.open(directory).read() as tx:
                assert (
                    tx.execute("SELECT * FROM source_publications ORDER BY context,trading_date,strategy").fetchall()
                    == publications
                )
            assert s.call("GET", f"runs/{wrun}")["status"] == "interrupted"
            for wid, _ in [waiting, ready]:
                assert not s.call("GET", f"workflows/{wid}")["authorized"]
            assert {r["run_id"] for r in s.call("GET", f"workflows/{ready[0]}/runs")["items"]} == {first}
            assert s.call("GET", "plans/" + loser)["status"] == "invalid"
            assert s.call("GET", f"reservations?order_id={oid}")["items"] == original
            assert s.call("GET", f"orders/{oid}/evidence")["total"] >= 2
            assert s.call("GET", f"runs/{first}/results")["total"] == 3
            assert len(s.window.commands) == 1
