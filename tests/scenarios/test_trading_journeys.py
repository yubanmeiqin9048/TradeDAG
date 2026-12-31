from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any

import pytest

from tests.support.scenes import BASE, OfflineMarketCapability, Scene, source, trade
from tests.support.terminal_fake import fill_fact, order_fact, position_fact
from tradedag.http.routes.events import event_stream
from tradedag.platform.db import DATABASE_NAME, WorkbenchDatabase
from tradedag.platform.events import ChangeFeed
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources import SourceHistoryCacheStore
from tradedag.trading.execution._sql import ExecutionStore

__all__ = [
    "BASE",
    "OfflineMarketCapability",
    "Scene",
    "_wait_sse_topics",
    "source",
    "trade",
]


def test_pending_buy_blocks_other_workflow_and_unit_until_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    scene.window.holdings = (position_fact("000001", "SZ", "300", "300"),)
    with scene.open() as s:
        buyer = s.setup_unit("买方单元", 6000)
        seller = s.setup_unit(
            "卖方单元",
            0,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 300,
                    "amount": 2700,
                    "fee": 0,
                    "bought": "2026-11-19",
                }
            ],
        )
        buy = s.graph({"s": source("auction_long"), "buy": trade(buyer)}, [("s", "buy")])
        sell = s.graph({"p": {"kind": "positions", "unit_ids": [seller]}, "sell": trade()}, [("p", "sell")])
        s.run(*buy)
        (original,) = s.call("GET", "plans")["items"]
        for graph, reason in ((sell, "反向"), (buy, "同向")):
            run = s.run(*graph)
            (batch,) = s.call("GET", f"batches?run_id={run}")["items"]
            assert s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"] == []
            (skip,) = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
            assert reason in skip["reason"]
            assert (skip["intent_id"], skip["blocking_plan_id"], skip["blocking_order_id"]) == (
                batch["intents"][0]["intent_id"],
                original["plan_id"],
                None,
            )
        mixed = s.graph(
            {
                "s": source("auction_long"),
                "buy": trade(buyer),
                "p": {"kind": "positions", "unit_ids": [seller]},
                "sell": trade(),
            },
            [("s", "buy"), ("p", "sell")],
        )
        (batch,) = s.call("GET", f"batches?run_id={s.run(*mixed)}")["items"]
        skips = {v["intent_id"]: v for v in s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]}
        by_action = {i["action"]: skips[i["intent_id"]] for i in batch["intents"]}
        assert by_action["buy"]["blocking_plan_id"] == original["plan_id"]
        assert by_action["sell"]["blocking_plan_id"] == original["plan_id"]
        assert s.call("GET", "plans")["items"] == [original]
        assert s.call("GET", "reservations")["total"] == 0
        s.clock.at = datetime.fromisoformat(original["deadline"])
        assert s.call("GET", "plans?status=pending")["total"] == 0
        s.run(*sell)
        (new,) = s.call("GET", "plans?status=pending")["items"]
        assert new["side"] == "sell" and new["position"]["unit_id"] == seller
        assert not s.window.commands

        order = s.call("POST", f"plans/{new['plan_id']}/confirm")
        oid = order["order_id"]
        s.clock.at = datetime.fromisoformat(new["deadline"]) + timedelta(seconds=1)
        missing = s.http.post(f"orders/{oid}/query", headers={"Idempotency-Key": "missing-original"})
        assert missing.status_code == 422 and missing.json()["code"] == "insufficient_evidence"
        assert s.call("GET", f"orders/{oid}")["termination"] == "unknown"

        def account_timeout(plugin: Any, deadline: Any, *, stop: Any = None) -> Any:
            del plugin, deadline, stop
            raise TimeoutError

        monkeypatch.setattr(s.plugin, "account", account_timeout)
        for graph, reason in ((buy, "反向"), (sell, "同向")):
            (batch,) = s.call("GET", f"batches?run_id={s.run(*graph)}")["items"]
            (skip,) = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
            assert reason in skip["reason"]
            assert (skip["blocking_order_id"], skip["blocking_plan_id"]) == (oid, None)
            assert s.call("GET", f"plans?batch_id={batch['batch_id']}")["total"] == 0
        assert len(s.window.commands) == 1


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


def test_background_plan_expiry_notifies_without_a_plan_request(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    db = WorkbenchDatabase.open(scene.path, components=ALL_SCHEMA_COMPONENTS)
    feed = ChangeFeed()
    with scene.open(change_feed=feed) as s:
        unit = s.setup_unit("到期测试", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.run(wid, rev)
        exec_store = ExecutionStore()
        with db.read() as tx:
            plans = exec_store.list_plans(tx, status="pending")
        assert plans

        async def observe_expiry() -> None:
            stream = event_stream(feed)
            try:
                assert await anext(stream) == ": connected\n\n"
                s.clock.at = max(plan.deadline for plan in plans)
                s.wake_scheduler()
                await _wait_sse_topics(stream, {"plans"})
                with db.read() as tx:
                    for plan in plans:
                        saved = exec_store.get_plan(tx, plan.plan_id)
                        assert (saved.status, saved.reason) == ("invalid", "固定计划已过期")
                assert not s.window.commands
            finally:
                await stream.aclose()

        asyncio.run(observe_expiry())


def test_plans_show_amount_and_spendable_resources_then_recheck_at_send(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.available_cash = Decimal(100000)
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        unit = s.setup_unit("同一笔资金", 60060)
        for strategy in ("auction_long", "morning_star"):
            s.run(*s.graph({"s": source(strategy), "b": trade(unit, shares=6000)}, [("s", "b")]))
        first, second = s.call("GET", "plans?status=pending")["items"]
        assert {p["position"]["security"]["code"] for p in (first, second)} == {"000001", "000002"}
        for plan in (first, second):
            view = s.call("GET", f"plans/{plan['plan_id']}/resources")
            assert Decimal(view["plan_amount"]) == 60000
            assert Decimal(view["account_available_cash"]) == 100000
            assert Decimal(view["unit_available_cash"]) == 60060
            assert view["remaining_holding_quota"] == 2
        assert s.call("GET", "reservations")["total"] == 0
        submitted = s.call("POST", f"plans/{first['plan_id']}/confirm")
        path = f"plans/{second['plan_id']}"
        view = s.call("GET", path + "/resources")
        assert Decimal(view["account_available_cash"]) == 39940
        assert Decimal(view["unit_available_cash"]) == 0 and view["remaining_holding_quota"] == 1
        rejected = s.http.post(path + "/confirm", headers={"Idempotency-Key": "second"})
        assert rejected.status_code == 409 and rejected.json()["code"] == "insufficient_assets"
        assert s.call("GET", path) == {**second, "status": "invalid", "reason": rejected.json()["message"]}
        assert s.call("GET", "orders")["total"] == 1 and len(s.window.commands) == 1
        s.window.orders = (
            order_fact(
                first["position"]["security"]["code"],
                "SZ",
                "买入",
                submitted["external_order_id"],
                s.clock.now().strftime("%Y%m%d"),
                quantity=first["shares"],
                filled=0,
                price=first["limit_price"],
                status="已报",
                cancelled=0,
                amount=0,
            ),
        )
        reconciliation = s.call("POST", "account/refresh")
        assert reconciliation["complete"], reconciliation
        observed = reconciliation["snapshot"]["received_at"]
        s.clock.at = datetime.fromisoformat(observed) + timedelta(seconds=20)
        saved = s.call("GET", path + "/resources")
        assert Decimal(saved["account_available_cash"]) == 39940
        assert saved["account_baseline"]["snapshot_received_at"] == observed
        assert saved["account_resource_issues"] == []
        s.clock.at += timedelta(days=1)
        stale = s.call("GET", path + "/resources")
        assert stale["account_baseline"] == saved["account_baseline"]
        assert stale["account_resource_issues"][0]["scope"] == "all"
        assert stale["account_available_cash"] is stale["account_sellable_shares"] is None


def test_unauthorized_trade_round_previews_plans_without_allowing_submission(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("候选单元", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": False})

        rid = s.run(wid, rev)
        result = next(r for r in s.call("GET", f"runs/{rid}/results")["items"] if r["node_id"] == "buy")
        assert (result["status"], result["total"], result["problem"]) == ("succeeded", 2, None)
        assert result["submission_problem"] is None
        assert s.call("GET", f"runs/{rid}/nodes/buy/ports/out/members")["total"] == 2
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        assert len(plans) == 2 and all(p["status"] == "preview" for p in plans)
        assert s.call("GET", "plans?status=pending")["total"] == 0
        resp = s.http.post(f"plans/{plans[0]['plan_id']}/confirm")
        assert resp.is_error and resp.json()["code"] == "unauthorized"
        assert not s.window.commands

        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
        assert s.call("GET", f"plans/{plans[0]['plan_id']}")["status"] == "preview"
        assert s.http.post(f"plans/{plans[0]['plan_id']}/confirm").is_error


def test_entry_controls_invalidate_only_owned_unsent_plans(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        unit = s.setup_unit("同图交易", 6000)
        wid, rev = s.graph(
            {"a": source("auction_long"), "b": source("morning_star"), "one": trade(unit), "two": trade(unit)},
            [("a", "one"), ("b", "two")],
            entries={"first": ["a"], "second": ["b"]},
        )
        path = f"workflows/{wid}"
        first = path + "/entries/first"

        def plan(entry: str, revision: str) -> str:
            rid = s.run(wid, revision, entry=entry)
            (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
            (pending,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
            return "plans/" + pending["plan_id"]

        original = plan("first", rev)
        other = plan("second", rev)
        s.call("PUT", first + "/authorization", {"environment": "live", "authorized": False})
        assert s.call("GET", original)["status"] == "invalid"
        s.call("PUT", first + "/authorization", {"environment": "live", "authorized": True})
        assert s.call("GET", original)["status"] == "invalid"
        before_pause = plan("first", rev)
        assert s.call("POST", first + "/pause")["live_authorized"]
        assert s.call("GET", before_pause)["status"] == "invalid"
        s.call("POST", first + "/resume")
        before_delete = plan("first", rev)
        graph = s.call("GET", path + "/revisions/" + rev)["graph"]
        saved = s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})
        assert all(e["live_authorized"] and not e["paused"] for e in s.call("GET", path + "/entries")["items"])
        assert s.call("GET", before_delete)["status"] == "pending"
        graph["nodes"] = [n for n in graph["nodes"] if n["node_id"] != "first"]
        graph["edges"] = [e for e in graph["edges"] if e["source_node_id"] != "first"]
        s.call("POST", path + "/revisions", {"expected_revision_id": saved["revision_id"], "graph": graph})
        assert s.call("GET", before_delete)["status"] == "invalid"
        assert s.call("GET", other)["status"] == "pending"
        s.call("POST", other + "/confirm")
        assert len(s.window.commands) == 1


def test_reauthorizing_during_planning_cannot_restore_old_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        unit = s.setup_unit("许可重验", 6000)
        wid, rev = s.graph({"s": source("auction_long"), "buy": trade(unit)}, [("s", "buy")])
        started, resume = Event(), Event()
        original_quotes = s.market_capability.quotes

        def delayed_quotes(securities: Any, deadline: datetime, *, fields: tuple[str, ...], stop: Any = None) -> Any:
            started.set()
            assert resume.wait(10)
            return original_quotes(securities, deadline, fields=fields, stop=stop)

        monkeypatch.setattr(s.market_capability, "quotes", delayed_quotes)
        rid = s.run(wid, rev, wait=False)
        try:
            assert started.wait(8)
            auth = f"workflows/{wid}/entries/entry/authorization"
            s.call("PUT", auth, {"environment": "live", "authorized": False})
            s.call("PUT", auth, {"environment": "live", "authorized": True})
        finally:
            monkeypatch.setattr(s.market_capability, "quotes", original_quotes)
            resume.set()
        s.wait_run(rid)
        result = next(r for r in s.call("GET", f"runs/{rid}/results")["items"] if r["node_id"] == "buy")
        assert result["total"] == 1
        assert s.call("GET", "plans?status=pending")["total"] == 0
        (preview_plan,) = s.call("GET", "plans?status=preview")["items"]
        assert s.http.post(f"plans/{preview_plan['plan_id']}/confirm").is_error
        s.run(wid, rev)
        assert s.call("GET", "plans?status=pending")["total"] == 1


def test_auto_round_finishes_while_terminal_send_is_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        unit = s.setup_unit("自动提交", 6000)
        wid, rev = s.graph({"s": source("auction_long"), "buy": trade(unit, confirmation="auto")}, [("s", "buy")])
        started, resume = Event(), Event()
        send = s.window.send

        def delayed_send(*args: Any) -> Any:
            started.set()
            assert resume.wait(15)
            return send(*args)

        monkeypatch.setattr(s.window, "send", delayed_send)
        rid = s.run(wid, rev, wait=False)
        try:
            assert started.wait(8)
            s.wait_run(rid)
            (order,) = s.call("GET", "orders")["items"]
            assert order["send_state"] == "possibly_sent"
        finally:
            resume.set()


@pytest.mark.parametrize("action", ["delete", "revoke"])
@pytest.mark.parametrize("send_first", [False, True])
def test_entry_control_races_fixed_plan_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, send_first: bool
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        unit = s.setup_unit("原单裁决", 6000)
        wid, rev = s.graph({"s": source("auction_long"), "buy": trade(unit)}, [("s", "buy")])
        s.run(wid, rev)
        (plan,) = s.call("GET", "plans")["items"]
        url = "plans/" + plan["plan_id"]
        s.clock.at += timedelta(seconds=6)
        started, resume = Event(), Event()
        if send_first:
            boundary: Any = s.window
            attribute = "send"
        else:
            boundary = s.market_capability
            attribute = "quotes"
        original = getattr(boundary, attribute)

        def delayed(*args: Any, **kwargs: Any) -> Any:
            started.set()
            assert resume.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(boundary, attribute, delayed)
        with ThreadPoolExecutor(max_workers=1) as worker:
            sent = worker.submit(s.http.post, url + "/confirm", headers={"Idempotency-Key": "send"})
            try:
                assert started.wait(8)
                path = f"workflows/{wid}"
                if action == "revoke":
                    auth = path + "/entries/entry/authorization"
                    s.call("PUT", auth, {"environment": "live", "authorized": False})
                    s.call("PUT", auth, {"environment": "live", "authorized": True})
                else:
                    graph = s.call("GET", path + "/revisions/" + rev)["graph"]
                    saved = s.call(
                        "POST", path + "/revisions", {"expected_revision_id": rev, "graph": {"nodes": [], "edges": []}}
                    )
                    s.call("POST", path + "/revisions", {"expected_revision_id": saved["revision_id"], "graph": graph})
                    entry = path + "/entries/entry"
                    resumed_entry = s.call("POST", entry + "/resume")
                    assert not resumed_entry["live_authorized"] and not resumed_entry["simulated_authorized"]
                    s.call("PUT", entry + "/authorization", {"environment": "live", "authorized": True})
            finally:
                resume.set()
            response = sent.result(timeout=10)
        if send_first:
            assert response.status_code == 200
            oid = response.json()["order_id"]
            assert s.call("POST", url + "/confirm")["order_id"] == oid
            (reservation,) = s.call("GET", f"reservations?order_id={oid}")["items"]
            assert reservation["status"] == "released"
            assert response.json()["send_state"] == "not_sent"
            assert s.window.commands == []
        else:
            assert response.status_code == 409 and s.call("GET", url)["status"] == "invalid"
            assert s.call("GET", "reservations")["total"] == s.call("GET", "orders")["total"] == 0
            assert not s.window.commands


def test_ready_trading_source_hands_off_while_observation_read_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    observe, release = Event(), Event()
    source_read = scene.source

    def delayed_source(strategy_id: str, trading_date: Any, deadline: datetime, observed: Any = ()) -> Any:
        if strategy_id == "half_past_ten":
            observe.set()
            assert release.wait(12)
        return source_read(strategy_id, trading_date, deadline, observed)

    monkeypatch.setattr(scene, "source", delayed_source)
    with scene.open() as s:
        s.pending.add("morning_star")
        unit = s.setup_unit("分支隔离", 6000)
        graph = s.graph(
            {"source": source("morning_star"), "buy": trade(unit), "observer": source("half_past_ten")},
            [("source", "buy")],
        )
        rid = s.run(*graph, wait=False)
        try:
            until = monotonic() + 4
            while monotonic() < until:
                results = s.call("GET", f"runs/{rid}/results")["items"]
                if "morning_star" in s.requests and any(
                    r["node_id"] == "source" and r["status"] == "waiting" for r in results
                ):
                    break
                sleep(0.02)
            else:
                pytest.fail("交易来源未进入等待")
            s.pending.clear()
            s.clock.at += timedelta(seconds=10)
            until = monotonic() + 4
            batches: list[dict[str, Any]] = []
            while not (batches := s.call("GET", f"batches?run_id={rid}")["items"]) and monotonic() < until:
                sleep(0.02)
            assert len(batches) == 1
            assert observe.wait(5)
            assert s.call("GET", f"plans?batch_id={batches[0]['batch_id']}")["total"] == 1
            assert s.call("GET", f"runs/{rid}")["status"] == "running"
        finally:
            release.set()
        s.wait_run(rid)
        assert s.call("GET", f"batches?run_id={rid}")["total"] == 1


def test_buy_waits_while_sell_hands_off_successful_paths_before_observer(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (position_fact("000001", "SZ", 300, 300),)
    with scene.open() as s:
        unit = s.setup_unit(
            "同图买卖",
            6000,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 300,
                    "amount": 2700,
                    "fee": 0,
                    "bought": "2026-11-19",
                }
            ],
        )
        s.pending.update(("morning_star", "half_past_ten"))
        invalid = s.formula("1/0")
        graph = s.graph(
            {
                "source": source("morning_star"),
                "buy": trade(unit),
                "positions": {"kind": "positions", "unit_ids": [unit]},
                "sell": trade(),
                "route": {
                    "kind": "route",
                    "match_mode": "exclusive",
                    "rules": [
                        {
                            "port_id": "rule-1",
                            "name": "满足",
                            "condition": {
                                "kind": "group",
                                "combine": "all",
                                "items": [
                                    {
                                        "kind": "compare",
                                        "left": {"kind": "formula", "use": invalid, "output": "值"},
                                        "comparison": {"operator": "gt", "threshold": {"kind": "constant", "value": 0}},
                                    }
                                ],
                            },
                        }
                    ],
                },
                "filtered": trade(),
                "observer": source("half_past_ten"),
            },
            [("source", "buy"), ("positions", "sell"), ("positions", "route"), ("route", "filtered")],
            entries={"buy-entry": ["source"], "sell-entry": ["positions", "observer"]},
        )
        buy = s.run(*graph, entry="buy-entry", wait=False)
        sell = s.run(*graph, entry="sell-entry", wait=False)
        until = monotonic() + 8
        items: list[dict[str, Any]] = []
        while not (items := s.call("GET", f"batches?run_id={sell}")["items"]) and monotonic() < until:
            sleep(0.02)
        (batch,) = items
        assert {i["node_id"] for i in batch["intents"]} == {"sell"}
        states = {r["node_id"]: r["status"] for r in s.call("GET", f"runs/{sell}/results")["items"]}
        assert states["filtered"] == "not_computable" and states["route"] == "partial"
        assert s.call("GET", f"runs/{buy}")["status"] == s.call("GET", f"runs/{sell}")["status"] == "running"
        s.pending.remove("morning_star")
        s.clock.at += timedelta(seconds=10)
        s.wait_run(buy)
        (other,) = s.call("GET", f"batches?run_id={buy}")["items"]
        assert [i["action"] for i in other["intents"]] == ["buy"]
        plans = s.call("GET", "plans")["items"]
        assert {(p["side"], p["batch_id"]) for p in plans} == {("buy", other["batch_id"]), ("sell", batch["batch_id"])}
        s.clock.at += timedelta(seconds=301)
        s.wait_run(sell, "timed_out")
        assert s.call("GET", f"batches?run_id={sell}")["total"] == 1


def test_restart_and_backup_preserve_permissions_and_archive_restores_paused(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    restored = tmp_path / "restored"
    with scene.open() as s:
        unit = s.setup_unit("恢复", 6000)
        wid, rev = s.graph({"s": source("auction_long"), "buy": trade(unit)}, [("s", "buy")])
        path = f"workflows/{wid}"
        entry = path + "/entries/entry"
        before = s.run(wid, rev)
        (plan,) = s.call("GET", "plans")["items"]
        assert plan["status"] == "pending"
        saved = s.call("POST", "backups")["backup_id"]
        s.call("POST", f"backups/{saved}/restore", {"directory": str(restored)})
        assert s.call("GET", "plans/" + plan["plan_id"])["status"] == "pending"
    for directory in (restored, scene.path):
        with scene.open(directory) as s:
            workflow = s.call("GET", path)
            (control,) = s.call("GET", path + "/entries")["items"]
            assert (
                not workflow["paused"]
                and workflow["run_state"] == "running"
                and workflow["live_authorized"]
                and workflow["simulated_authorized"]
                and not control["paused"]
                and control["live_authorized"]
                and control["simulated_authorized"]
            )
            assert s.call("GET", "plans/" + plan["plan_id"])["status"] == "invalid"
            assert s.call("GET", f"runs/{before}")["entry_id"] == "entry"
            after = s.run(wid, rev)
            (after_batch,) = s.call("GET", f"batches?run_id={after}")["items"]
            after_plans = s.call("GET", f"plans?batch_id={after_batch['batch_id']}")["items"]
            assert after_plans and all(p["status"] == "pending" for p in after_plans)
            assert s.call("GET", "plans?status=pending")["total"] == 1
            s.call("PUT", entry + "/authorization", {"environment": "live", "authorized": False})
            assert s.call("GET", "plans?status=pending")["total"] == 0
            s.call("POST", path + "/archive")
            wf = s.call("POST", path + "/restore")
            (control,) = s.call("GET", path + "/entries")["items"]
            assert (
                wf["paused"]
                and wf["run_state"] == "paused"
                and not wf["live_authorized"]
                and not wf["simulated_authorized"]
                and control["paused"]
                and not control["live_authorized"]
                and not control["simulated_authorized"]
            )
            assert s.call("GET", "plans?status=pending")["total"] == 0


def test_reconciliation_status_uses_last_successful_collection_time(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        collected_at = scene.clock.now()
        s.call("POST", "terminal/connect")
        scene.clock.at += timedelta(seconds=1)
        status = next(v for v in s.call("GET", "status") if v["service"] == "reconciliation")
        assert status["state"] == "available" and status["reason"] is None
        assert datetime.fromisoformat(status["checked_at"]) == collected_at


def test_cancelling_one_plan_allows_only_future_rounds_to_plan_it_again(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("取消计划", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        s.run(wid, rev)
        first, other = s.call("GET", "plans?status=pending")["items"]
        blocked_run = s.run(wid, rev)
        (blocked_batch,) = s.call("GET", f"batches?run_id={blocked_run}")["items"]
        blocked_plans = "plans?batch_id=" + blocked_batch["batch_id"]
        assert s.call("GET", blocked_plans)["total"] == 0

        path = "plans/" + first["plan_id"]
        key = {"Idempotency-Key": "cancel-first"}
        response: Any = None
        for _ in range(2):
            response = s.http.post(path + "/cancel", headers=key)
            assert response.status_code == 200
            assert response.json() == {**first, "status": "invalid", "reason": "用户已取消计划"}
        assert response is not None
        assert s.call("GET", path) == response.json()
        assert s.call("GET", "plans?status=invalid&limit=1")["items"] == [response.json()]
        assert s.call("GET", "plans?status=pending")["items"] == [other]
        assert s.http.post(path + "/confirm", headers=key).status_code == 409
        assert s.call("GET", "orders")["total"] == 0
        assert not s.window.commands

        new_run = s.run(wid, rev)
        (new_batch,) = s.call("GET", f"batches?run_id={new_run}")["items"]
        (fresh,) = s.call("GET", "plans?batch_id=" + new_batch["batch_id"])["items"]
        assert fresh["position"] == first["position"] and fresh["plan_id"] != first["plan_id"]
        assert s.call("GET", blocked_plans)["total"] == 0
        sent_path = "plans/" + other["plan_id"]
        order = s.call("POST", sent_path + "/confirm")
        reservations = s.call("GET", "reservations?order_id=" + order["order_id"])["items"]
        assert reservations and reservations[0]["status"] == "active"
        refused = s.http.post(sent_path + "/cancel", headers=key)
        assert refused.status_code == 409
        assert refused.json()["code"] == "blocked"
        assert refused.json()["order"] == s.call("GET", "orders/" + order["order_id"])
        assert refused.json()["order"]["cancel_state"] == "none"
        assert s.call("GET", "reservations?order_id=" + order["order_id"])["items"] == reservations
        assert s.call("POST", sent_path + "/confirm")["order_id"] == order["order_id"]
        assert len(s.window.commands) == 1
        latest = s.call("POST", "plans/" + fresh["plan_id"] + "/cancel")
        assert s.call("GET", "plans?status=invalid&limit=1")["items"] == [latest]


def test_two_sources_to_ranked_fixed_plan_and_original(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("候选单元", 6000)
        use = s.formula("DYNAINFO(7)")
        nodes = {
            "a": source("auction_long"),
            "b": source("morning_star"),
            "union": {"kind": "set", "operation": "union"},
            "route": {
                "kind": "route",
                "match_mode": "exclusive",
                "rules": [
                    {
                        "port_id": "rule-1",
                        "name": "满足",
                        "condition": {
                            "kind": "group",
                            "combine": "all",
                            "items": [
                                {
                                    "kind": "compare",
                                    "left": {"kind": "formula", "use": use, "output": "值"},
                                    "comparison": {"operator": "ge", "threshold": {"kind": "constant", "value": 10}},
                                }
                            ],
                        },
                    }
                ],
            },
            "sort": {
                "kind": "sort",
                "method": "lexicographic",
                "terms": [
                    {"value": {"kind": "formula", "use": use, "output": "值"}, "direction": "descending", "weight": 1}
                ],
            },
            "take": {"kind": "take", "count": 1},
            "manual": trade(unit, shares=500),
            "auto": trade(unit, 2, "auto", shares=500),
        }
        wid, rev = s.graph(
            nodes,
            [
                ("a", "union"),
                ("b", "union"),
                ("union", "route"),
                ("route", "sort"),
                ("sort", "take"),
                ("take", "manual"),
                ("take", "auto"),
            ],
        )
        rid = s.run(wid, rev)
        ranked = s.call("GET", f"runs/{rid}/nodes/sort/ports/out/members")["items"]
        assert [(v["subject"]["code"], v["rank"], v["score"]) for v in ranked] == [("000002", 1, 11), ("000001", 2, 10)]
        assert set(ranked[0]["source_ids"]) == {"niulai/auction_long", "niulai/morning_star"}
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        (plan,) = s.call("GET", "plans?batch_id=" + batch["batch_id"])["items"]
        assert plan["main_node_id"] == "manual" and len(plan["intent_ids"]) == 1
        (skip,) = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        assert "manual" in skip["conflicting_node_ids"]
        assert (plan["status"], Decimal(plan["limit_price"]), plan["shares"], Decimal(plan["estimated_fee"])) == (
            "pending",
            10,
            500,
            5,
        )
        observed = s.call("GET", "status")
        by_service = {v["service"]: v for v in observed}
        assert all(
            by_service[name]["state"] == "available" and by_service[name]["checked_at"]
            for name in ("sources", "market", "terminal")
        )
        assert not s.window.commands
        order = s.call("POST", "plans/" + plan["plan_id"] + "/confirm")
        assert s.window.commands == ["buy 000002 10.00 500 -notip"] and order["plan_id"] == plan["plan_id"]


def test_two_units_sell_partial_duplicate_and_late_fill(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (position_fact("000001", "SZ", "500", "500"),)
    with scene.open() as s:

        def lot(n: int, amount: int, day: str) -> list[dict[str, Any]]:
            return [
                {"security": {"market": "SZ", "code": "000001"}, "shares": n, "amount": amount, "fee": 0, "bought": day}
            ]

        a = s.setup_unit("甲", 0, lot(300, 2400, "2026-11-18"))
        b = s.setup_unit("乙", 0, lot(200, 2200, "2026-11-19"))
        use = s.formula("DYNAINFO(7)")
        wid, rev = s.graph(
            {
                "positions": {"kind": "positions", "unit_ids": [a, b]},
                "sort": {
                    "kind": "sort",
                    "method": "lexicographic",
                    "terms": [
                        {
                            "value": {"kind": "formula", "use": use, "output": "值"},
                            "direction": "ascending",
                            "weight": 1,
                        }
                    ],
                },
                "sell": trade(),
            },
            [("positions", "sort"), ("sort", "sell")],
        )
        rid = s.run(wid, rev)
        (member,) = s.call("GET", f"runs/{rid}/nodes/sort/ports/out/members")["items"]
        assert member["rank"] == 1 and member["subject"]["code"] == "000001"
        assert [(h["unit_id"], h["shares"]) for h in member["holdings"]] == sorted([(a, 300), (b, 200)])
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

        def state() -> tuple[Any, Any, list[Any]]:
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


def test_waiting_entry_does_not_block_competing_plans_and_restart_only_queries_original(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("共享", 6000)
        s.pending.add("morning_star")
        graph = s.graph(
            {
                "slow_src": source("morning_star"),
                "slow_buy": trade(unit, shares=500),
                "fast_src": source("auction_long"),
                "take": {"kind": "take", "count": 1},
                "fast_buy": trade(unit, shares=500),
            },
            [("slow_src", "slow_buy"), ("fast_src", "take"), ("take", "fast_buy")],
            entries={"waiting": ["slow_src"], "ready": ["fast_src"]},
        )
        expired = s.run(*graph, entry="waiting", wait=False)
        s.clock.at += timedelta(seconds=301)
        s.wait_run(expired, "timed_out")
        assert not s.window.commands
        observing = s.run(*graph, entry="waiting", wait=False)
        first = s.run(*graph, entry="ready")
        assert s.call("GET", f"runs/{observing}")["status"] == "running"
        s.pending.clear()
        s.clock.at += timedelta(seconds=10)
        s.wait_run(observing)
        plans = s.call("GET", "plans")["items"]
        assert len(plans) == 2
        s.pending.add("half_past_ten")
        restart_wait = s.graph({"src": source("half_past_ten")}, [])
        wrun = s.run(*restart_wait, wait=False)

        def confirm(plan: dict[str, Any]) -> Any:
            return s.http.post("plans/" + plan["plan_id"] + "/confirm", headers={"Idempotency-Key": "race"})

        with sqlite3.connect(s.path / DATABASE_NAME) as conn:
            conn.execute(
                "CREATE TRIGGER reject_reservation AFTER INSERT ON wb_reservation BEGIN SELECT RAISE(ABORT,'offline failure'); END"
            )
        failed = confirm(plans[0])
        assert failed.status_code == 503 and failed.json()["code"] == "commit_unknown"
        assert not s.window.commands and s.call("GET", "orders")["total"] == s.call("GET", "reservations")["total"] == 0
        with sqlite3.connect(s.path / DATABASE_NAME) as conn:
            conn.execute("DROP TRIGGER reject_reservation")
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(confirm, plans))
        assert sorted(r.status_code for r in responses) == [200, 409]
        order = next(r.json() for r in responses if r.is_success)
        oid = order["order_id"]
        loser = next(p["plan_id"] for p in plans if p["plan_id"] != order["plan_id"])
        assert len(s.window.commands) == 1
        original = s.call("GET", f"reservations?order_id={oid}")["items"]
        assert Decimal(original[0]["cash"]) == 5005
        source_store = SourceHistoryCacheStore(scene.path, synchronous="OFF")
        today = s.clock.now().date()
        s.wake_scheduler()
        deadline = monotonic() + 15
        try:
            while True:
                progress = source_store.get_progress("niulai", "half_past_ten", today)
                if progress is not None:
                    break
                assert monotonic() < deadline, s.call("GET", f"runs/{wrun}")
                sleep(0.005)
        finally:
            source_store.close()
        saved = s.call("POST", "backups")["backup_id"]
        copy = tmp_path / "restored"
        s.call("POST", f"backups/{saved}/restore", {"directory": str(copy)})
        assert s.call("GET", f"runs/{wrun}")["status"] == "running"
        s.call("POST", f"workflows/{graph[0]}/entries/ready/pause")
        s.call("PUT", f"workflows/{graph[0]}/entries/ready/authorization", {"environment": "live", "authorized": False})
        assert s.call("GET", f"reservations?order_id={oid}")["items"] == original
    for directory in [copy, scene.path]:
        with scene.open(directory) as s:
            if directory == scene.path:
                check_store = SourceHistoryCacheStore(directory, synchronous="OFF")
                try:
                    assert check_store.get_progress("niulai", "half_past_ten", today) == progress
                finally:
                    check_store.close()
            assert s.call("GET", f"runs/{wrun}")["status"] == "interrupted"
            runs = s.call("GET", f"workflows/{graph[0]}/runs")["items"]
            assert {r["run_id"] for r in runs if r["entry_id"] == "ready"} == {first}
            historical = s.call("GET", f"runs/{first}")
            assert historical["revision_id"] == graph[1] and historical["entry_id"] == "ready"
            assert set(historical["node_ids"]) == {"fast_src", "take", "fast_buy"}
            revision = s.call("GET", f"workflows/{graph[0]}/revisions/{graph[1]}")
            assert any(n["node_id"] == "waiting" for n in revision["graph"]["nodes"])
            assert s.call("GET", "plans/" + loser)["status"] == "invalid"
            assert s.call("GET", f"reservations?order_id={oid}")["items"] == original
            assert s.call("GET", f"orders/{oid}/evidence")["total"] >= 2
            assert s.call("GET", f"runs/{first}/results")["total"] == 3
            assert len(s.window.commands) == 1


def test_pending_overview_returns_single_snapshot_and_status_changes_notify_sse(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    feed = ChangeFeed()
    with scene.open(change_feed=feed) as s:
        unit = s.setup_unit("首屏聚合", 6000)
        wid, rev = s.graph({"source": source("auction_long"), "buy": trade(unit)}, [("source", "buy")])
        run_id = s.run(wid, rev)

        overview = s.call("GET", "pending")
        assert len(overview["pending_plans"]) == 1
        assert overview["authorized_plans"] == []
        assert overview["invalid_plans"] == []
        assert overview["unknown_orders"] == []
        assert overview["evidence_orders"] == []
        assert overview["failed_runs"] == []
        assert overview["timed_out_runs"] == []
        assert "recent_runs" not in overview
        assert [r["run_id"] for r in s.call("GET", "runs")["items"]] == [run_id]
        assert [u["unit_id"] for u in overview["units"]] == [unit]
        assert [w["workflow_id"] for w in overview["workflows"]] == [wid]

        plan_id = overview["pending_plans"][0]["plan_id"]
        s.call("POST", f"plans/{plan_id}/cancel")
        after_cancel = s.call("GET", "pending")
        assert after_cancel["pending_plans"] == []
        assert [p["plan_id"] for p in after_cancel["invalid_plans"]] == [plan_id]

        async def observe_status() -> None:
            stream = event_stream(feed)
            try:
                assert await anext(stream) == ": connected\n\n"
                s.call("POST", "terminal/connect")
                await _wait_sse_topics(stream, {"status"})
            finally:
                await stream.aclose()

        asyncio.run(observe_status())
