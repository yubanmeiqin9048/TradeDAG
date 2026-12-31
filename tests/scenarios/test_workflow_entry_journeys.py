from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import pytest
from tradedag_sdk import Problem
from tradedag_sdk.sources import SourceObservation

from tests.support.scenes import Scene, source
from tests.support.terminal_fake import position_fact


def trade(
    unit: str | list[str] | tuple[str, ...] | None = None,
    priority: int = 0,
    confirmation: str = "manual",
    *,
    shares: int = 200,
) -> dict[str, Any]:
    rule = {
        "priority": priority,
        "confirmation": confirmation,
        "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
    }
    if not unit:
        return {
            "kind": "trade",
            "action": "sell",
            "unit_scope": "inherit",
            "unit_ids": [],
            "sizing": {"mode": "all"},
            "rule": rule,
        }
    unit_ids = [unit] if isinstance(unit, str) else list(unit)
    return {
        "kind": "trade",
        "action": "buy",
        "unit_scope": "fixed",
        "unit_ids": unit_ids,
        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
        "rule": rule,
    }


def node(node_id: str, config: dict[str, Any]) -> dict[str, Any]:
    if config["kind"] == "trigger":
        config = {
            "schedule": {"mode": "manual"},
            "run_seconds": 300,
            "result_seconds": 60,
            "plan_seconds": 60,
            **config,
        }
    return {"node_id": node_id, "config": config, "x": 0, "y": 0, "enabled": True, "name": ""}


def edge(
    a: str,
    b: str,
    kind: str,
    source_port: str | None = None,
    target_port: str | None = None,
    edge_id: str | None = None,
) -> dict[str, Any]:
    sp = source_port or ("start" if kind == "start" else "out")
    tp = target_port or ("start" if kind == "start" else "in")
    default_id = f"{a}:{sp}-{b}:{tp}" if (source_port is not None or target_port is not None) else f"{a}-{b}"
    return {
        "edge_id": edge_id or default_id,
        "source_node_id": a,
        "source_port_id": sp,
        "target_node_id": b,
        "target_port_id": tp,
        "kind": kind,
    }


def test_entry_duration_settings_round_trip_and_reject_nonpositive_values(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    defaults = {"run_seconds": 300, "result_seconds": 60, "plan_seconds": 60}
    custom = {"run_seconds": 93, "result_seconds": 27, "plan_seconds": 14}
    with scene.open() as s:
        wid, first = s.graph({"s": source("morning_star")}, [])
        path = f"workflows/{wid}/revisions"
        graph = s.call("GET", f"{path}/{first}")["graph"]
        config = graph["nodes"][0]["config"]
        assert {field: config[field] for field in defaults} == defaults
        config.update(custom, run_seconds=0)
        rejected = s.http.post(path, json={"expected_revision_id": first, "graph": graph})
        assert rejected.status_code == 422 and rejected.json()["code"] == "invalid"
        config.update(custom)
        revision = s.call("POST", path, {"expected_revision_id": first, "graph": graph})
    with scene.open() as s:
        assert s.call("GET", f"{path}/{revision['revision_id']}")["graph"] == graph
        assert s.call("GET", f"{path}/{first}")["graph"]["nodes"][0]["config"] == {**config, **defaults}


def test_entry_cannot_borrow_another_input(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        w = s.call("POST", "workflows", {"name": "汇合"})
        graph = {
            "nodes": [
                node("first", {"kind": "trigger", "name": "甲"}),
                node("second", {"kind": "trigger", "name": "乙"}),
                node("a", source("auction_long")),
                node("b", source("morning_star")),
                node("union", {"kind": "set", "operation": "union"}),
            ],
            "edges": [
                edge("first", "a", "start"),
                edge("second", "b", "start"),
                edge("a", "union", "data"),
                edge("b", "union", "data"),
            ],
        }
        path = f"workflows/{w['workflow_id']}/revisions"
        body = {"expected_revision_id": w["revision_id"], "graph": graph}
        response = s.http.post(path, json=body)
        assert response.is_error
        failure = response.json()
        assert (failure["entry_id"], failure["node_id"], failure["edge_id"]) == ("first", "union", "b-union")
        graph["edges"].extend([edge("first", "b", "start"), edge("second", "a", "start")])
        assert s.call("POST", path, body)["graph"] == {**graph, "annotations": []}


def test_manual_entries_isolate_waiting_runs_and_shared_results(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        s.pending.add("auction_long")
        unit = s.setup_unit("观察", 6000)
        w = s.call("POST", "workflows", {"name": "共享工作台"})
        path = f"workflows/{w['workflow_id']}"
        graph = {
            "nodes": [
                node("slow", {"kind": "trigger", "name": "等待"}),
                node("fast", {"kind": "trigger", "name": "检查"}),
                node("pending", source("auction_long")),
                node("shared", {"kind": "positions", "unit_ids": [unit]}),
                node("unused", source("morning_star")),
            ],
            "edges": [
                edge("slow", "pending", "start"),
                edge("slow", "shared", "start"),
                edge("fast", "shared", "start"),
            ],
        }

        def save(rev: str) -> str:
            return str(
                s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})["revision_id"]
            )

        rev = save(w["revision_id"])
        second = s.call("GET", path + "/entries?offset=1&limit=1")
        assert second["total"] == 2 and second["refreshed_at"] == s.clock.at.isoformat()
        assert [entry["entry_id"] for entry in second["items"]] == ["fast"]
        assert s.call("GET", path + "/entries?offset=2&limit=1")["items"] == []
        controls = s.call("GET", path + "/entries")["items"]
        assert {e["entry_id"] for e in controls} == {"slow", "fast"}
        assert all(e["paused"] and not e["live_authorized"] and not e["simulated_authorized"] for e in controls)
        s.call("PUT", path + "/authorization", {"environment": "live", "authorized": True})

        def trigger(entry: str, key: str, revision: str) -> Any:
            return s.http.post(
                path + f"/entries/{entry}/runs", json={"revision_id": revision}, headers={"Idempotency-Key": key}
            )

        assert trigger("slow", "paused", rev).json()["code"] == "paused"
        s.call("POST", path + "/resume")
        assert s.call("GET", path)["run_state"] == "running"
        assert s.call("GET", path + "/runs")["total"] == 0
        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(lambda k: trigger("slow", k, rev), ["one", "two"]))
        accepted, rejected = sorted(responses, key=lambda response: response.status_code)
        slow = accepted.json()
        assert accepted.is_success and rejected.status_code == 409
        assert rejected.json()["current_run_id"] == slow["run_id"]
        assert set(slow["node_ids"]) == {"pending", "shared"}
        assert (slow["run_seconds"], slow["result_seconds"], slow["plan_seconds"]) == (300, 60, 60)
        assert slow["entry_id"] == "slow"
        key = accepted.request.headers["Idempotency-Key"]
        new_rev = save(rev)
        assert trigger("slow", "still-busy", new_rev).json()["current_run_id"] == slow["run_id"]
        assert trigger("slow", key, rev).json()["run_id"] == slow["run_id"]
        fast = trigger("fast", "check", new_rev).json()
        s.wait_run(fast["run_id"])

        def results(run: dict[str, Any]) -> dict[str, Any]:
            return {r["node_id"]: r for r in s.call("GET", f"runs/{run['run_id']}/results")["items"]}

        until = monotonic() + 5
        states: dict[str, Any] = {}
        while monotonic() < until:
            states = results(slow)
            if states["pending"]["status"] == "waiting" and states["shared"]["status"] == "succeeded" and s.requests:
                break
            sleep(0.02)
        assert states["pending"]["status"] == "waiting" and states["shared"]["status"] == "succeeded"
        assert set(s.requests) == {"auction_long"}
        s.call("POST", path + "/entries/slow/pause")
        assert s.call("GET", f"runs/{slow['run_id']}")["status"] == "interrupted"

        assert set(results(fast)) == {"shared"}
        assert results(slow)["shared"]["result_id"] != results(fast)["shared"]["result_id"]
        assert s.call("GET", path + "/runs")["total"] == 2
        assert fast["revision_id"] == new_rev and fast["entry_id"] == "fast"

        copied = s.call("POST", path + "/copy", {"name": "副本"})
        copies = s.call("GET", f"workflows/{copied['workflow_id']}/entries")["items"]
        assert {e["name"] for e in copies} == {"等待", "检查"}
        assert all(
            e["entry_id"] not in {"fast", "slow"}
            and e["paused"]
            and not e["live_authorized"]
            and not e["simulated_authorized"]
            for e in copies
        )


def test_closed_trading_date_is_recorded_in_manual_source_result(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        s.clock.at += timedelta(days=1)
        w = s.call("POST", "workflows", {"name": "周末检查"})
        path = f"workflows/{w['workflow_id']}"
        graph = {
            "nodes": [node("entry", {"kind": "trigger", "name": "人工检查"}), node("source", source("auction_long"))],
            "edges": [edge("entry", "source", "start")],
        }
        revision = s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        s.call("POST", path + "/resume")
        s.call("POST", path + "/entries/entry/resume")
        run = s.call("POST", path + "/entries/entry/runs", {"revision_id": revision["revision_id"]})
        s.wait_run(run["run_id"], expected_status="failed")
        (result,) = s.call("GET", f"runs/{run['run_id']}/results")["items"]
        assert "交易日" in result["problem"]["message"]
        assert not s.requests


def test_graph_save_identifies_changed_shared_paths_and_entry_lifecycle(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        s.pending.add("auction_long")
        wid, rev = s.graph(
            {"shared": source("auction_long"), "other": source("morning_star")},
            [],
            entries={"one": ["shared"], "two": ["shared"], "three": ["other"]},
        )
        path = f"workflows/{wid}"
        active = s.run(wid, rev, wait=False, entry="two")
        graph = s.call("GET", f"{path}/revisions/{rev}")["graph"]
        shared = next(n for n in graph["nodes"] if n["node_id"] == "shared")
        shared["config"]["strategy_id"] = "morning_star"
        graph["nodes"] = [n for n in graph["nodes"] if n["node_id"] != "two"]
        graph["edges"] = [e for e in graph["edges"] if e["source_node_id"] != "two"]
        graph["nodes"].append(node("four", {"kind": "trigger", "name": "副本"}))
        graph["edges"].append(edge("four", "shared", "start"))
        body = {"expected_revision_id": rev, "graph": graph}
        preview = s.call("POST", path + "/revision-impact", body)
        assert s.call("GET", f"runs/{active}")["status"] == "running"
        saved = s.call("POST", path + "/revisions", body)
        assert preview == saved["affected_entries"]
        assert {(i["entry_id"], i["change"]) for i in saved["affected_entries"]} == {
            ("one", "updated"),
            ("two", "deleted"),
            ("four", "created"),
        }
        assert s.call("GET", f"runs/{active}")["status"] == "interrupted"
        assert {
            (e["entry_id"], e["paused"], e["live_authorized"], e["simulated_authorized"])
            for e in s.call("GET", path + "/entries")["items"]
        } == {
            ("one", False, True, True),
            ("three", False, True, True),
            ("four", True, False, False),
        }


def test_formula_save_fixes_all_current_entries_and_preserves_old_run_and_plan(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        unit = s.setup_unit("交易", 6000)
        use = s.formula("1")
        sort = {
            "kind": "sort",
            "method": "lexicographic",
            "terms": [
                {"value": {"kind": "formula", "use": use, "output": "值"}, "direction": "descending", "weight": 1}
            ],
        }
        nodes = {
            "source": source("auction_long"),
            "sort": sort,
            "buy": trade(unit),
            "observer": source("morning_star"),
            "take": {"kind": "take", "count": 1},
        }
        wid, rev = s.graph(
            nodes,
            [("source", "sort"), ("sort", "take"), ("take", "buy")],
            entries={"one": ["source", "observer"], "two": ["source"], "other": ["observer"]},
        )
        second, _ = s.graph({"src": source("auction_long"), "again": sort}, [("src", "again")])
        s.pending.add("morning_star")
        rid = s.run(wid, rev, wait=False, entry="one")
        until = monotonic() + 8
        plans: list[dict[str, Any]] = []
        while not (plans := s.call("GET", "plans")["items"]) and monotonic() < until:
            sleep(0.025)
        (plan,) = plans
        run = s.call("GET", f"runs/{rid}")
        assert run["status"] == "running" and plan["status"] == "pending"
        path = f"workflows/{wid}"
        graph = s.call("GET", f"{path}/revisions/{rev}")["graph"]
        next(n for n in graph["nodes"] if n["node_id"] == "take")["config"]["count"] = 2
        durations = {"run_seconds": 180, "result_seconds": 45, "plan_seconds": 25}
        for n in graph["nodes"]:
            if n["node_id"] in {"one", "two"}:
                n["config"].update(durations)
        saved = s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})
        assert {i["entry_id"] for i in saved["affected_entries"]} == {"one", "two"}
        definition = s.call("GET", "formulas/value")
        formula_preview = s.call("GET", "formulas/value/impact")
        definition["text"] = "值:2;"
        response = s.http.put("formulas/value", json=definition)
        assert response.is_success
        receipt = response.json()
        assert formula_preview == receipt["affected_entries"]
        assert sorted((i["workflow_id"], i["entry_id"]) for i in receipt["affected_entries"]) == sorted(
            [
                (wid, "one"),
                (wid, "two"),
                (second, "entry"),
            ]
        )
        assert s.call("GET", f"plans/{plan['plan_id']}") == plan
        assert s.call("GET", f"runs/{rid}") == run
        assert s.call("GET", path + "/runs")["total"] == 1
        new_run = s.run(wid, saved["revision_id"], entry="two")
        admitted = s.call("GET", f"runs/{new_run}")
        assert {field: admitted[field] for field in durations} == durations
        assert {field: run[field] for field in durations} == {
            "run_seconds": 300,
            "result_seconds": 60,
            "plan_seconds": 60,
        }
        for run_id, expected_text, expected_revision in (
            (rid, "值:1;", rev),
            (new_run, "值:2;", saved["revision_id"]),
        ):
            result = next(r for r in s.call("GET", f"runs/{run_id}/results")["items"] if r["node_id"] == "sort")
            (snapshot,) = result["snapshot_ids"]
            assert s.call("GET", f"snapshots/{snapshot}")["definition"]["text"] == expected_text
            assert s.call("GET", f"runs/{run_id}")["revision_id"] == expected_revision
        other = s.call("GET", f"workflows/{second}")
        s.call(
            "POST",
            f"workflows/{second}/revisions",
            {
                "expected_revision_id": other["revision_id"],
                "graph": {"nodes": [], "edges": []},
            },
        )
        assert {(i["workflow_id"], i["entry_id"]) for i in s.call("GET", "formulas/value/impact")} == {
            (wid, "one"),
            (wid, "two"),
        }
        graph["nodes"] = [n for n in graph["nodes"] if n["node_id"] != "one"]
        graph["edges"] = [e for e in graph["edges"] if e["source_node_id"] != "one"]
        deleted = s.call("POST", path + "/revisions", {"expected_revision_id": saved["revision_id"], "graph": graph})
        assert [(i["entry_id"], i["change"]) for i in deleted["affected_entries"]] == [("one", "deleted")]
        assert s.call("GET", f"runs/{rid}")["status"] == "interrupted"
        assert s.call("GET", f"plans/{plan['plan_id']}")["status"] == "invalid"
        assert not s.window.commands


def test_shared_positions_use_admitting_entry_deadlines(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (position_fact("000001", "SZ", "300", "300"),)
    with scene.open() as s:
        unit = s.setup_unit(
            "共享持仓",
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
        schedule = {"mode": "interval", "seconds": 1, "windows": [{"start": "10:00:01", "end": "10:00:02"}]}
        wid, rev = s.graph(
            {
                "manual": {
                    "kind": "trigger",
                    "name": "手动",
                    "schedule": {"mode": "manual"},
                    "run_seconds": 17,
                    "result_seconds": 50,
                    "plan_seconds": 21,
                },
                "auto": {
                    "kind": "trigger",
                    "name": "自动",
                    "schedule": schedule,
                    "run_seconds": 70,
                    "result_seconds": 23,
                    "plan_seconds": 48,
                },
                "positions": {"kind": "positions", "unit_ids": [unit]},
                "sell": trade(),
            },
            [("positions", "sell")],
            entries={"manual": ["positions"], "auto": ["positions"]},
        )
        start = s.clock.at
        actual = start + timedelta(seconds=1, milliseconds=350)
        s.advance(actual)
        (auto,) = s.call("GET", f"workflows/{wid}/runs")["items"]
        s.wait_run(auto["run_id"], advance_clock=False)
        assert auto["entry_id"] == "auto"
        assert (
            auto["started_at"] == actual.isoformat()
            and auto["deadline"] == (actual + timedelta(seconds=70)).isoformat()
        )
        assert (auto["result_seconds"], auto["plan_seconds"]) == (23, 48)
        positions = next(
            r for r in s.call("GET", f"runs/{auto['run_id']}/results")["items"] if r["node_id"] == "positions"
        )
        observed = datetime.fromisoformat(positions["inputs"][0]["received_at"])
        assert positions["deadline"] == (observed + timedelta(seconds=23)).isoformat()
        (plan,) = s.call("GET", "plans?status=pending")["items"]
        assert plan["deadline"] == positions["deadline"]

        s.clock.at = start + timedelta(seconds=25)
        rid = s.run(wid, rev, entry="manual")
        manual = s.call("GET", f"runs/{rid}")
        positions = next(r for r in s.call("GET", f"runs/{rid}/results")["items"] if r["node_id"] == "positions")
        assert (manual["run_seconds"], manual["result_seconds"], manual["plan_seconds"]) == (17, 50, 21)
        assert manual["deadline"] == positions["deadline"] == (start + timedelta(seconds=42)).isoformat()
        (plan,) = s.call("GET", "plans?status=pending")["items"]
        assert plan["deadline"] == manual["deadline"]


def test_long_entry_durations_still_obey_the_submission_phase(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (position_fact("000001", "SZ", "300", "300"),)
    with scene.open() as s:
        unit = s.setup_unit(
            "按交易阶段截止",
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
        seconds = 7200
        wid, rev = s.graph(
            {
                "entry": {
                    "kind": "trigger",
                    "name": "持仓检查",
                    "schedule": {"mode": "manual"},
                    "run_seconds": seconds,
                    "result_seconds": seconds,
                    "plan_seconds": seconds,
                },
                "p": {"kind": "positions", "unit_ids": [unit]},
                "sell": trade(),
            },
            [("p", "sell")],
        )
        rid = s.run(wid, rev)
        run = s.call("GET", f"runs/{rid}")
        assert (run["run_seconds"], run["result_seconds"], run["plan_seconds"]) == (seconds, seconds, seconds)
        (plan,) = s.call("GET", "plans?status=pending")["items"]
        assert datetime.fromisoformat(plan["deadline"]).time().isoformat() == "11:30:00"


@pytest.mark.parametrize("publishes", [True, False])
def test_source_wait_deadline_and_completed_result_deadline(tmp_path: Path, publishes: bool) -> None:
    scene = Scene(tmp_path / "live")
    start = scene.clock.at.replace(hour=9, minute=29, second=40)
    scene.clock.at = start
    scene.auction_codes = ["000001"]
    cutoff = start + timedelta(seconds=20)
    with scene.open() as s:
        wid, rev = s.graph(
            {
                "entry": {"kind": "trigger", "name": "发布", "schedule": {"mode": "manual"}, "run_seconds": 80},
                "src": source("auction_long"),
                "take": {"kind": "take", "count": 1},
            },
            [("src", "take")],
        )
        rid = s.run(wid, rev, wait=False)

        def results(run: str) -> dict[str, Any]:
            return {r["node_id"]: r for r in s.call("GET", f"runs/{run}/results")["items"]}

        until = monotonic() + 8
        while monotonic() < until and results(rid)["src"]["deadline"] != cutoff.isoformat():
            sleep(0.02)
        waiting = results(rid)["src"]
        assert (waiting["status"], waiting["deadline"]) == ("waiting", cutoff.isoformat())
        stamp: dict[str, Any] | None = None
        if publishes:
            s.auction_codes.append("000002")
            s.clock.at = start + timedelta(seconds=10)
            s.wake_scheduler()
            s.wait_run(rid, advance_clock=False)
            ready = results(rid)
            assert ready["src"]["total"] == 2
            assert ready["src"]["deadline"] == ready["take"]["deadline"] == (start + timedelta(seconds=80)).isoformat()
            stamp = ready["src"]["inputs"][0]
            assert stamp is not None
            received_at = datetime.fromisoformat(stamp["received_at"])
            assert received_at.tzinfo is not None
            assert received_at < cutoff
        else:
            s.clock.at = cutoff
            s.wake_scheduler()
            s.wait_run(rid, expected_status="failed", advance_clock=False)
            failed = results(rid)["src"]
            assert failed["problem"]["code"] == "timeout"
            assert failed["deadline"] == cutoff.isoformat()
        s.clock.at = cutoff + timedelta(seconds=5)
        s.auction_codes = []
        fresh = results(s.run(wid, rev))["src"]
        if publishes:
            assert fresh["inputs"] == [stamp] and fresh["total"] == 2
        else:
            assert fresh["status"] == "succeeded" and fresh["total"] == 0
            received_at = datetime.fromisoformat(fresh["inputs"][0]["received_at"])
            assert received_at.tzinfo is not None
            assert received_at > cutoff


def test_waiting_confirmation_expires_on_original_plan_deadline_after_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        start = s.clock.at
        unit = s.setup_unit("确认期限", 6000)
        s.pending.add("auction_long")
        wid, rev = s.graph(
            {
                "entry": {
                    "kind": "trigger",
                    "name": "买入检查",
                    "run_seconds": 80,
                    "result_seconds": 36,
                    "plan_seconds": 25,
                    "schedule": {
                        "mode": "interval",
                        "seconds": 1,
                        "windows": [{"start": "10:00:01", "end": "10:00:03"}],
                    },
                },
                "src": source("auction_long"),
                "buy": trade(unit),
            },
            [("src", "buy")],
        )
        s.advance(start + timedelta(seconds=1))
        (run,) = s.call("GET", f"workflows/{wid}/runs")["items"]
        s.advance(start + timedelta(seconds=2))
        assert s.call("GET", f"workflows/{wid}/entries")["items"][0]["latest_skip"]["current_run_id"] == run["run_id"]
        revision_path = f"workflows/{wid}/revisions"
        graph = s.call("GET", f"{revision_path}/{rev}")["graph"]
        config = next(n["config"] for n in graph["nodes"] if n["node_id"] == "entry")
        config.update(run_seconds=44, result_seconds=9, plan_seconds=7)
        new_rev = s.call("POST", revision_path, {"expected_revision_id": rev, "graph": graph})["revision_id"]
        s.pending.clear()
        generated = start + timedelta(seconds=15)
        s.clock.at = generated
        s.wait_run(run["run_id"], advance_clock=False)
        (plan,) = s.call("GET", "plans")["items"]
        assert plan["deadline"] == (generated + timedelta(seconds=25)).isoformat()
        path = f"plans/{plan['plan_id']}"
        (batch,) = s.call("GET", f"batches?run_id={run['run_id']}")["items"]
        assert batch["plan_seconds"] == 25 and batch["intents"][0]["deadline"] == run["deadline"]
        proof = s.call("GET", f"runs/{run['run_id']}/results")["items"]

        duplicate = s.run(wid, new_rev)
        (batch,) = s.call("GET", f"batches?run_id={duplicate}")["items"]
        (skip,) = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        assert batch["plan_seconds"] == 7 and skip["blocking_plan_id"] == plan["plan_id"]
        assert s.call("GET", path) == plan

        s.clock.at = generated + timedelta(seconds=6)
        account = scene.plugin.account

        def unreadable_cash(plugin: Any, deadline: Any, *, stop: Any = None) -> Any:
            return replace(account(plugin, deadline, stop=stop), available_cash=None, frozen_cash=None)

        monkeypatch.setattr(scene.plugin, "account", unreadable_cash)
        assert s.call("POST", "account/refresh")["checks"]["cash"]["state"] == "failed"
        confirmed = s.http.post(path + "/confirm", headers={"Idempotency-Key": "confirm"})
        assert confirmed.json()["code"] == "read_failed"
        assert s.call("GET", path) == {**plan, "status": "authorized", "reason": "等待有效账户证据"}
        s.clock.at = generated + timedelta(seconds=25)
        monkeypatch.setattr(scene.plugin, "account", account)
        assert s.call("GET", path) == {**plan, "status": "invalid", "reason": "固定计划已过期"}
        assert s.call("GET", f"runs/{run['run_id']}/results")["items"] == proof
        assert s.call("GET", "orders")["total"] == 0 and not s.window.commands


def test_short_round_ends_source_wait_at_its_own_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(tmp_path / "live")
    scene.clock.at = scene.clock.at.replace(hour=9, minute=29)

    def unavailable(*_args: Any, **_kwargs: Any) -> SourceObservation:
        return SourceObservation(
            "failed",
            problem=Problem("read_failed", "离线测试暂时无法读取来源"),
            next_check_at=scene.clock.now() + timedelta(seconds=10),
        )

    monkeypatch.setattr(scene, "source", unavailable)
    with scene.open() as s:
        wid, rev = s.graph(
            {
                "entry": {"kind": "trigger", "name": "发布前检查", "schedule": {"mode": "manual"}, "run_seconds": 12},
                "src": source("auction_long"),
            },
            [],
        )
        rid = s.run(wid, rev, wait=False)
        until = monotonic() + 8
        waiting: dict[str, Any] = {}
        while monotonic() < until:
            (waiting,) = s.call("GET", f"runs/{rid}/results")["items"]
            if waiting["status"] == "waiting" and waiting["problem"]:
                break
            sleep(0.02)
        assert waiting["problem"]["code"] == "read_failed"
        s.clock.at += timedelta(seconds=12)
        s.wake_scheduler()
        s.wait_run(rid, expected_status="timed_out", advance_clock=False)
        (result,) = s.call("GET", f"runs/{rid}/results")["items"]
        assert result["deadline"] == s.clock.at.isoformat()
        assert result["status"] == "timed_out" and result["problem"]["code"] == "timeout"
        assert "本轮" in result["problem"]["message"]


def test_daily_entry_runs_at_its_beijing_second(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        start = s.clock.at
        unit = s.setup_unit("观察", 6000)
        w = s.call("POST", "workflows", {"name": "每日检查"})
        path = f"workflows/{w['workflow_id']}"
        schedule = {"mode": "daily", "times": ["10:00:30"]}
        graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "定时检查", "schedule": schedule}),
                node("positions", {"kind": "positions", "unit_ids": [unit]}),
            ],
            "edges": [edge("entry", "positions", "start")],
        }
        s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        s.call("POST", path + "/resume")
        s.call("POST", path + "/entries/entry/resume")
        (entry,) = s.call("GET", path + "/entries")["items"]
        due = start + timedelta(seconds=30)
        assert entry["schedule"] == schedule
        assert entry["next_scheduled_at"] == due.isoformat()
        actual = (due + timedelta(milliseconds=350)).astimezone(UTC)
        s.advance(actual)
        (run,) = s.call("GET", path + "/runs")["items"]
        assert (datetime.fromisoformat(run["scheduled_at"]), datetime.fromisoformat(run["started_at"])) == (due, actual)
        s.wait_run(run["run_id"])
        rev = s.call("GET", path)["revision_id"]
        s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})
        s.advance(due + timedelta(milliseconds=875))
        assert s.call("GET", path + "/runs")["total"] == 1
        assert s.call("GET", path + "/entries")["items"][0]["skip_count"] == 0


def test_interval_positions_keep_running_while_daily_source_waits(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        start = s.clock.at
        unit = s.setup_unit("观察", 6000)
        s.pending.add("auction_long")
        w = s.call("POST", "workflows", {"name": "买卖检查"})
        path = f"workflows/{w['workflow_id']}"
        schedule = {
            "mode": "interval",
            "seconds": 30,
            "windows": [{"start": "10:00:05", "end": "10:01:05"}, {"start": "13:00:07", "end": "13:01:08"}],
        }
        graph = {
            "nodes": [
                node(
                    "buy", {"kind": "trigger", "name": "等待来源", "schedule": {"mode": "daily", "times": ["10:00:05"]}}
                ),
                node("sell", {"kind": "trigger", "name": "检查持仓", "schedule": schedule}),
                node("source", source("auction_long")),
                node("positions", {"kind": "positions", "unit_ids": [unit]}),
            ],
            "edges": [edge("buy", "source", "start"), edge("sell", "positions", "start")],
        }
        rev = s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        s.call("POST", path + "/resume")
        for eid in ("buy", "sell"):
            s.call("POST", path + f"/entries/{eid}/resume")
        s.advance(start + timedelta(seconds=5))
        runs = {r["entry_id"]: r for r in s.call("GET", path + "/runs")["items"]}
        assert set(runs) == {"buy", "sell"}
        s.wait_run(runs["sell"]["run_id"])
        assert s.call("GET", "runs/" + runs["buy"]["run_id"])["status"] == "running"
        graph["nodes"][0]["config"]["schedule"] = schedule
        s.call("POST", path + "/revisions", {"expected_revision_id": rev["revision_id"], "graph": graph})
        s.advance(start + timedelta(seconds=35))
        assert s.call("GET", path + "/runs")["total"] == 3
        buy, sell = s.call("GET", path + "/entries")["items"]
        assert buy["current_run_id"] == runs["buy"]["run_id"]
        skipped = buy["latest_skip"]
        assert skipped["reason"] == "busy" and skipped["current_run_id"] == buy["current_run_id"]
        assert skipped["scheduled_at"] == (start + timedelta(seconds=35)).isoformat()
        assert sell["skip_count"] == 0
        assert sell["next_scheduled_at"] == start.replace(hour=13, minute=0, second=7).isoformat()
        for at in [start + timedelta(seconds=65), start.replace(hour=12), start.replace(hour=13)]:
            s.advance(at)
            assert s.call("GET", path + "/runs")["total"] == 3
        s.advance(start.replace(hour=13, second=7))
        assert s.call("GET", path + "/runs")["total"] == 5
    scene.clock.at = start.replace(hour=13, second=38)
    with scene.open() as s:
        assert s.call("GET", path + "/runs")["total"] == 5
        (skip,) = s.call("GET", path + "/entries/buy/skips")["items"]
        assert skip == skipped
        s.advance(start.replace(hour=13, second=39))

        assert s.call("GET", path + "/runs")["total"] == 5
        s.advance(start.replace(hour=14))
        manual = s.call("POST", path + "/entries/sell/runs", {"revision_id": s.call("GET", path)["revision_id"]})
        assert manual["scheduled_at"] is None


def test_schedule_validation_and_calendar_coverage(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        start = s.clock.at
        w = s.call("POST", "workflows", {"name": "日历"})
        path = f"workflows/{w['workflow_id']}"
        schedule: dict[str, Any] = {
            "mode": "interval",
            "seconds": 30,
            "windows": [{"start": "13:00:30", "end": "11:29:30"}],
        }
        graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "持仓检查", "schedule": schedule}),
                node("src", source("auction_long")),
            ],
            "edges": [edge("entry", "src", "start")],
        }
        invalid = s.http.post(path + "/inspect", json=graph)
        assert invalid.status_code == 200
        inspected = invalid.json()
        assert inspected["valid"] is False and any(item["node_id"] == "entry" for item in inspected["issues"])
        schedule["windows"] = [{"start": "11:29:30", "end": "13:00:30"}]
        s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        s.call("POST", path + "/resume")
        s.call("POST", path + "/entries/entry/resume")
        s.advance(start.replace(hour=11, minute=30))
        (noon_run,) = s.call("GET", path + "/runs")["items"]
        s.wait_run(noon_run["run_id"], advance_clock=False)
        assert (
            s.call("GET", path + "/entries")["items"][0]["next_scheduled_at"]
            == start.replace(hour=11, minute=30, second=30).isoformat()
        )
        saturday = start.replace(hour=11, minute=29, second=30) + timedelta(days=1)
        s.advance(saturday)
        (entry,) = s.call("GET", path + "/entries")["items"]
        assert entry["next_scheduled_at"] == (saturday + timedelta(days=2)).isoformat()
        assert entry["latest_skip"] is None and s.call("GET", path + "/runs")["total"] == 1
        s.advance(start.replace(year=2099, hour=11, minute=29, second=30))
        (entry,) = s.call("GET", path + "/entries")["items"]
        assert "交易日历" in entry["schedule_problem"] and entry["next_scheduled_at"] is None
        assert entry["latest_skip"]["reason"] == "calendar_unknown"
        assert s.call("GET", path + "/runs")["total"] == 1


def test_port_wired_workflow_saves_reopens_triggers_and_rejects_invalid_wiring(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000002", "600000"]
    scene.window.holdings = (position_fact("000001", "SZ", "200", "200"),)
    with scene.open() as s:
        raw_node_types = s.call("GET", "field-catalog")["node_types"]
        node_types = {item["kind"]: item for item in raw_node_types}
        assert len(raw_node_types) == len(node_types)
        assert [p["port_id"] for p in node_types["trigger"]["ports"]] == ["start"]
        assert [p["port_id"] for p in node_types["source"]["ports"]] == ["start", "out"]
        assert [p["port_id"] for p in node_types["trade"]["ports"]] == ["in"]

        unit = s.setup_unit(
            "端口测试单元",
            20000,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 200,
                    "amount": 1800,
                    "fee": 0,
                    "bought": "2026-11-19",
                }
            ],
        )
        use = s.formula("DYNAINFO(7)")
        wf = s.call("POST", "workflows", {"name": "显式端口差集"})
        path = f"workflows/{wf['workflow_id']}"
        graph = {
            "nodes": [
                node("entry-buy", {"kind": "trigger", "name": "买入入口"}),
                node("entry-sell", {"kind": "trigger", "name": "卖出入口"}),
                node("src-main", source("auction_long")),
                node("src-exclude", source("morning_star")),
                node("diff", {"kind": "set", "operation": "difference"}),
                node(
                    "sort",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": use, "output": "值"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
                node("buy", trade(unit)),
                node("pos", {"kind": "positions", "unit_ids": [unit]}),
                node("sell", trade()),
            ],
            "edges": [
                edge("entry-buy", "src-main", "start"),
                edge("entry-buy", "src-exclude", "start"),
                edge("entry-sell", "pos", "start"),
                edge("src-exclude", "diff", "data", target_port="subtrahend"),
                edge("src-main", "diff", "data", target_port="minuend"),
                edge("diff", "sort", "data"),
                edge("sort", "buy", "data"),
                edge("pos", "sell", "data"),
            ],
        }

        bad_port = {
            **graph,
            "edges": [
                *graph["edges"][:-1],
                edge("pos", "sell", "data", target_port="missing"),
            ],
        }
        resp = s.http.post(path + "/revisions", json={"expected_revision_id": wf["revision_id"], "graph": bad_port})
        assert resp.status_code == 422
        assert (resp.json()["node_id"], resp.json()["port_id"], resp.json()["field"]) == (
            "sell",
            "missing",
            "target_port_id",
        )

        bad_type = {
            **graph,
            "edges": [
                *graph["edges"][:-1],
                edge("src-main", "sell", "data"),
            ],
        }
        resp = s.http.post(path + "/revisions", json={"expected_revision_id": wf["revision_id"], "graph": bad_type})
        assert resp.status_code == 422 and resp.json()["node_id"] == "sell"

        saved = s.call("POST", path + "/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})
        rev_id = saved["revision_id"]
        saved_graph = saved["graph"]
        s.call("POST", path + "/resume")
        for eid in ("entry-buy", "entry-sell"):
            s.call("POST", path + f"/entries/{eid}/resume")
            s.call("PUT", path + f"/entries/{eid}/authorization", {"environment": "live", "authorized": True})

    with scene.open() as s:
        reopened = s.call("GET", f"{path}/revisions/{rev_id}")["graph"]
        assert reopened == saved_graph
        assert reopened["edges"] == graph["edges"]
        for eid in ("entry-buy", "entry-sell"):
            s.call("PUT", path + f"/entries/{eid}/authorization", {"environment": "live", "authorized": True})

        buy_run = s.call("POST", f"{path}/entries/entry-buy/runs", {"revision_id": rev_id})
        s.wait_run(buy_run["run_id"])
        buy_results = {r["node_id"]: r for r in s.call("GET", f"runs/{buy_run['run_id']}/results")["items"]}
        diff_members = s.call("GET", f"runs/{buy_run['run_id']}/nodes/diff/ports/out/members")["items"]
        assert [m["subject"]["code"] for m in diff_members] == ["600000"]
        assert buy_results["buy"]["total"] == 1
        (buy_batch,) = s.call("GET", f"batches?run_id={buy_run['run_id']}")["items"]
        assert [i["position"]["security"]["code"] for i in buy_batch["intents"] if i["node_id"] == "buy"] == ["600000"]

        sell_run = s.call("POST", f"{path}/entries/entry-sell/runs", {"revision_id": rev_id})
        s.wait_run(sell_run["run_id"])
        sell_results = {r["node_id"]: r for r in s.call("GET", f"runs/{sell_run['run_id']}/results")["items"]}
        assert sell_results["sell"]["total"] == 1
        (sell_batch,) = s.call("GET", f"batches?run_id={sell_run['run_id']}")["items"]
        assert [i["position"]["security"]["code"] for i in sell_batch["intents"] if i["node_id"] == "sell"] == [
            "000001"
        ]


def test_incomputable_port_gate_and_rejudge_journey(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(tmp_path / "live")
    codes = [f"6000{i:02d}" for i in range(10)]
    scene.window.holdings = tuple(position_fact(code, "SH", "100", "100") for code in codes)

    def short_histories(
        securities: tuple[Any, ...], spec: Any, as_of: datetime, deadline: datetime, *, stop: Any = None
    ) -> dict[Any, Any]:
        del spec, as_of, deadline, stop
        return {security: Problem("history_short", "历史 K 线不足 60 根", subject=security) for security in securities}

    monkeypatch.setattr(scene.market_capability, "histories", short_histories)

    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {
                "commission_rate": "0.001",
                "minimum_commission": "5",
                "transfer_fee_rate": "0",
                "stamp_tax_rate": "0.001",
                "etf_commission_rate": "0.00025",
                "etf_minimum_commission": "5",
            },
        )
        unit = s.call(
            "POST",
            "units",
            {"environment": "live", "name": "重判单元", "max_holdings": 10},
        )["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
        aid = s.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "cash": 50000,
                "account_snapshot_id": account["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SH", "code": code},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 0,
                        "bought": "2026-11-02" if idx < 6 else "2026-11-18",
                    }
                    for idx, code in enumerate(codes)
                ],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{aid}/confirm")

        def make_formula(fid: str, name: str, expr: str, window: int = 1) -> dict[str, Any]:
            saved = s.call(
                "PUT",
                f"formulas/{fid}",
                {
                    "formula_id": fid,
                    "name": name,
                    "text": f"值:{expr};",
                    "parameters": [],
                    "outputs": [{"name": "值", "kind": "number"}],
                },
            )
            req = saved["definition"]["input_requirement"]
            inputs = (
                None
                if req["mode"] == "none"
                else {
                    "period": "day",
                    "adjustment": "none",
                    "include_in_progress": False,
                    "window": window if req["uses_recursive_window"] else None,
                }
            )
            return {
                "formula_id": fid,
                "outputs": ["值"],
                "parameters": {},
                "inputs": inputs,
            }

        ma60_use = make_formula("ma60", "MA60", "MA(C,60)", window=60)
        held_use = make_formula("held", "持有交易日数", "持有交易日数")
        const_use = make_formula("const", "纯常量", "1")
        s.call(
            "PUT",
            "formulas/mixed_multi",
            {
                "formula_id": "mixed_multi",
                "name": "混合多输出",
                "text": "A:C;B:1;",
                "parameters": [],
                "outputs": [
                    {"name": "A", "kind": "number"},
                    {"name": "B", "kind": "number"},
                ],
            },
        )
        mixed_multi_use = {
            "formula_id": "mixed_multi",
            "outputs": ["A", "B"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": None},
        }

        def route_cfg(
            use: dict[str, Any], op: str, threshold: float, *, show_incomputable: bool = False
        ) -> dict[str, Any]:
            return {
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
                                    "comparison": {
                                        "operator": op,
                                        "threshold": {"kind": "constant", "value": threshold},
                                        "upper": None,
                                    },
                                }
                            ],
                        },
                        "custom_name": False,
                    }
                ],
                "show_incomputable": show_incomputable,
            }

        wf = s.call("POST", "workflows", {"name": "不可计算重判"})
        path = f"workflows/{wf['workflow_id']}"
        rev_id = wf["revision_id"]

        illegal_graphs = [
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "盘中"}),
                    node("pos", {"kind": "positions", "unit_ids": [unit]}),
                    node("r1", route_cfg(ma60_use, "gt", 0, show_incomputable=True)),
                    node("sell", trade()),
                ],
                "edges": [
                    edge("entry", "pos", "start"),
                    edge("pos", "r1", "data"),
                    edge("r1", "sell", "data", source_port="incomputable"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "盘中"}),
                    node("pos", {"kind": "positions", "unit_ids": [unit]}),
                    node("r1", route_cfg(ma60_use, "gt", 0, show_incomputable=True)),
                    node(
                        "sort",
                        {
                            "kind": "sort",
                            "method": "lexicographic",
                            "terms": [
                                {
                                    "value": {"kind": "formula", "use": held_use, "output": "值"},
                                    "direction": "descending",
                                    "weight": 1,
                                }
                            ],
                        },
                    ),
                    node("sell", trade()),
                ],
                "edges": [
                    edge("entry", "pos", "start"),
                    edge("pos", "r1", "data"),
                    edge("r1", "sort", "data", source_port="incomputable"),
                    edge("sort", "sell", "data"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "盘中"}),
                    node("pos", {"kind": "positions", "unit_ids": [unit]}),
                    node("r1", route_cfg(ma60_use, "gt", 0, show_incomputable=True)),
                    node("r_const", route_cfg(const_use, "gt", 0)),
                    node("sell", trade()),
                ],
                "edges": [
                    edge("entry", "pos", "start"),
                    edge("pos", "r1", "data"),
                    edge("r1", "r_const", "data", source_port="incomputable"),
                    edge("r_const", "sell", "data", source_port="rule-1"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "盘中"}),
                    node("pos", {"kind": "positions", "unit_ids": [unit]}),
                    node("r1", route_cfg(ma60_use, "gt", 0, show_incomputable=False)),
                    node("r2", route_cfg(held_use, "ge", 5)),
                ],
                "edges": [
                    edge("entry", "pos", "start"),
                    edge("pos", "r1", "data"),
                    edge("r1", "r2", "data", source_port="incomputable"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "盘中"}),
                    node("pos", {"kind": "positions", "unit_ids": [unit]}),
                    node("r1", route_cfg(ma60_use, "gt", 0, show_incomputable=True)),
                    node(
                        "r_multi_any",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "rule-1",
                                    "name": "任一",
                                    "condition": {
                                        "kind": "group",
                                        "combine": "all",
                                        "items": [
                                            {
                                                "kind": "group",
                                                "combine": "any",
                                                "items": [
                                                    {
                                                        "kind": "compare",
                                                        "left": {
                                                            "kind": "formula",
                                                            "use": {**mixed_multi_use, "outputs": ["A"]},
                                                            "output": "A",
                                                        },
                                                        "comparison": {
                                                            "operator": "gt",
                                                            "threshold": {"kind": "constant", "value": 0},
                                                            "upper": None,
                                                        },
                                                    },
                                                    {
                                                        "kind": "compare",
                                                        "left": {
                                                            "kind": "formula",
                                                            "use": {**mixed_multi_use, "outputs": ["B"]},
                                                            "output": "B",
                                                        },
                                                        "comparison": {
                                                            "operator": "eq",
                                                            "threshold": {"kind": "constant", "value": 1},
                                                            "upper": None,
                                                        },
                                                    },
                                                ],
                                            }
                                        ],
                                    },
                                    "custom_name": False,
                                }
                            ],
                            "show_incomputable": False,
                        },
                    ),
                    node("sell", trade()),
                ],
                "edges": [
                    edge("entry", "pos", "start"),
                    edge("pos", "r1", "data"),
                    edge("r1", "r_multi_any", "data", source_port="incomputable"),
                    edge("r_multi_any", "sell", "data", source_port="rule-1"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "盘中"}),
                    node("pos", {"kind": "positions", "unit_ids": [unit]}),
                    node("r1", route_cfg(ma60_use, "gt", 0, show_incomputable=True)),
                    node(
                        "r_multi_all",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "rule-1",
                                    "name": "全部",
                                    "condition": {
                                        "kind": "group",
                                        "combine": "all",
                                        "items": [
                                            {
                                                "kind": "group",
                                                "combine": "all",
                                                "items": [
                                                    {
                                                        "kind": "compare",
                                                        "left": {
                                                            "kind": "formula",
                                                            "use": {**mixed_multi_use, "outputs": ["A"]},
                                                            "output": "A",
                                                        },
                                                        "comparison": {
                                                            "operator": "gt",
                                                            "threshold": {"kind": "constant", "value": 0},
                                                            "upper": None,
                                                        },
                                                    },
                                                    {
                                                        "kind": "compare",
                                                        "left": {
                                                            "kind": "formula",
                                                            "use": {**mixed_multi_use, "outputs": ["B"]},
                                                            "output": "B",
                                                        },
                                                        "comparison": {
                                                            "operator": "eq",
                                                            "threshold": {"kind": "constant", "value": 2},
                                                            "upper": None,
                                                        },
                                                    },
                                                ],
                                            }
                                        ],
                                    },
                                    "custom_name": False,
                                }
                            ],
                            "show_other": True,
                            "show_incomputable": False,
                        },
                    ),
                    node("sell", trade()),
                ],
                "edges": [
                    edge("entry", "pos", "start"),
                    edge("pos", "r1", "data"),
                    edge("r1", "r_multi_all", "data", source_port="incomputable"),
                    edge("r_multi_all", "sell", "data", source_port="other"),
                ],
            },
        ]
        for bad in illegal_graphs:
            resp = s.http.post(path + "/revisions", json={"expected_revision_id": rev_id, "graph": bad})
            assert resp.status_code == 422 and resp.json()["code"] == "invalid"

        valid_graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "盘中"}),
                node("pos", {"kind": "positions", "unit_ids": [unit]}),
                node("r_ma60", route_cfg(ma60_use, "gt", 0, show_incomputable=True)),
                node("r_held", {**route_cfg(held_use, "ge", 5, show_incomputable=False), "show_other": True}),
                node("sell_match", trade()),
                node("sell_other", trade()),
            ],
            "edges": [
                edge("entry", "pos", "start"),
                edge("pos", "r_ma60", "data"),
                edge("r_ma60", "r_held", "data", source_port="incomputable"),
                edge("r_held", "sell_match", "data", source_port="rule-1"),
                edge("r_held", "sell_other", "data", source_port="other"),
            ],
        }
        saved = s.call("POST", path + "/revisions", {"expected_revision_id": rev_id, "graph": valid_graph})
        rev_id = saved["revision_id"]
        s.call("POST", path + "/resume")
        s.call("POST", path + "/entries/entry/resume")
        s.call("PUT", path + "/entries/entry/authorization", {"environment": "live", "authorized": True})

        run = s.call("POST", f"{path}/entries/entry/runs", {"revision_id": rev_id})
        s.wait_run(run["run_id"], expected_status="partial")
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run['run_id']}/results")["items"]}

        assert results["r_ma60"]["status"] == "partial"
        assert results["r_ma60"]["total"] == 0 and results["r_ma60"]["skipped_total"] == 10
        inc_items = s.call("GET", f"runs/{run['run_id']}/nodes/r_ma60/ports/incomputable/members")["items"]
        assert len(inc_items) == 10
        assert all(item["problem"]["code"] == "history_short" for item in inc_items)

        match_members = s.call("GET", f"runs/{run['run_id']}/nodes/r_held/ports/rule-1/members")["items"]
        other_members = s.call("GET", f"runs/{run['run_id']}/nodes/r_held/ports/other/members")["items"]
        assert [m["subject"]["code"] for m in match_members] == codes[:6]
        assert [m["subject"]["code"] for m in other_members] == codes[6:]
        (batch,) = s.call("GET", f"batches?run_id={run['run_id']}")["items"]
        assert [i["position"]["security"]["code"] for i in batch["intents"] if i["node_id"] == "sell_match"] == codes[
            :6
        ]
        assert [i["position"]["security"]["code"] for i in batch["intents"] if i["node_id"] == "sell_other"] == codes[
            6:
        ]

        plans = s.call("GET", "plans")["items"]
        planned_codes = sorted(p["position"]["security"]["code"] for p in plans)
        assert planned_codes == codes


def test_nested_routing_explicit_set_merges_and_batch_planning_journey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002", "600000", "600003"]
    orig_source = scene.source

    def source_with_empty(
        strategy_id: str, trading_date: Any, deadline: datetime, observed: Any = ()
    ) -> SourceObservation:
        if strategy_id == "morning_star":
            now = scene.clock.now()
            return SourceObservation("complete", (), received_at=now, available_at=now)
        return orig_source(strategy_id, trading_date, deadline, observed)

    monkeypatch.setattr(scene, "source", source_with_empty)
    scene.window.holdings = (
        position_fact("000001", "SZ", "100", "100"),
        position_fact("600000", "SH", "100", "100"),
    )
    orig_histories = scene.market_capability.histories

    def partial_histories(
        securities: Any, spec: Any, as_of: datetime, deadline: datetime, *, stop: Any = None
    ) -> dict[Any, Any]:
        out = orig_histories(securities, spec, as_of, deadline, stop=stop)
        for security in securities:
            if security.code == "600003":
                out[security] = Problem("history_short", "历史 K 线不足", subject=security)
        return out

    monkeypatch.setattr(scene.market_capability, "histories", partial_histories)

    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {
                "commission_rate": "0.001",
                "minimum_commission": "5",
                "transfer_fee_rate": "0",
                "stamp_tax_rate": "0.001",
                "etf_commission_rate": "0.00025",
                "etf_minimum_commission": "5",
            },
        )
        unit = s.call("POST", "units", {"environment": "live", "name": "汇合单元", "max_holdings": 3})["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
        aid = s.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "cash": 50000,
                "account_snapshot_id": account["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "000001"},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 0,
                        "bought": "2026-11-02",
                    },
                    {
                        "security": {"market": "SH", "code": "600000"},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 0,
                        "bought": "2026-11-18",
                    },
                ],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{aid}/confirm")

        def make_formula(fid: str, name: str, expr: str, window: int = 5) -> dict[str, Any]:
            saved = s.call(
                "PUT",
                f"formulas/{fid}",
                {
                    "formula_id": fid,
                    "name": name,
                    "text": f"值:{expr};",
                    "parameters": [],
                    "outputs": [{"name": "值", "kind": "number"}],
                },
            )
            req = saved["definition"]["input_requirement"]
            inputs = (
                None
                if req["mode"] == "none"
                else {
                    "period": "day",
                    "adjustment": "none",
                    "include_in_progress": False,
                    "window": window if req["uses_recursive_window"] else None,
                }
            )
            return {
                "formula_id": fid,
                "outputs": ["值"],
                "parameters": {},
                "inputs": inputs,
            }

        ma_use = make_formula("ma5", "MA5", "MA(C,5)", window=5)
        held_use = make_formula("held", "持有天数", "持有交易日数", window=1)
        const_use = make_formula("const", "纯常量", "1", window=1)

        def cond(use: dict[str, Any], op: str, threshold: float) -> dict[str, Any]:
            return {
                "kind": "compare",
                "left": {"kind": "formula", "use": use, "output": "值"},
                "comparison": {"operator": op, "threshold": {"kind": "constant", "value": threshold}, "upper": None},
            }

        wf = s.call("POST", "workflows", {"name": "嵌套分流与显式汇合"})
        path = f"workflows/{wf['workflow_id']}"
        rev_id = wf["revision_id"]

        graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "统一入口"}),
                node("src_main", source("auction_long")),
                node("src_empty", source("morning_star")),
                node("pos", {"kind": "positions", "unit_ids": [unit]}),
                node(
                    "r1",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "rule-a",
                                "name": "达标",
                                "condition": {"kind": "group", "combine": "all", "items": [cond(ma_use, "gt", 0)]},
                                "custom_name": False,
                            },
                            {
                                "port_id": "rule-b",
                                "name": "零命中",
                                "condition": {"kind": "group", "combine": "all", "items": [cond(ma_use, "lt", 0)]},
                                "custom_name": False,
                            },
                        ],
                        "show_incomputable": True,
                    },
                ),
                node(
                    "r_nested",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "nested-zero",
                                "name": "超高",
                                "condition": {"kind": "group", "combine": "all", "items": [cond(ma_use, "gt", 9999)]},
                                "custom_name": False,
                            },
                        ],
                    },
                ),
                node(
                    "r_empty",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "empty-hit",
                                "name": "空来源命中",
                                "condition": {"kind": "group", "combine": "all", "items": [cond(ma_use, "gt", 0)]},
                                "custom_name": False,
                            },
                        ],
                    },
                ),
                node(
                    "r_const",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "const-pass",
                                "name": "纯常量",
                                "condition": {"kind": "group", "combine": "all", "items": [cond(const_use, "gt", 0)]},
                                "custom_name": False,
                            },
                        ],
                    },
                ),
                node(
                    "r_pos",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "held-ok",
                                "name": "满5日",
                                "condition": {"kind": "group", "combine": "all", "items": [cond(held_use, "ge", 5)]},
                                "custom_name": False,
                            },
                        ],
                    },
                ),
                node("u_same", {"kind": "set", "operation": "union"}),
                node("d_same", {"kind": "set", "operation": "difference"}),
                node("d_sub_unknown", {"kind": "set", "operation": "difference"}),
                node("u_mixed", {"kind": "set", "operation": "union"}),
                node("buy_mixed", trade(unit)),
                node("buy_dup", trade(unit)),
                node("buy_diff_unknown", trade(unit)),
                node("sell_pos", trade()),
            ],
            "edges": [
                edge("entry", "src_main", "start"),
                edge("entry", "src_empty", "start"),
                edge("entry", "pos", "start"),
                edge("src_main", "r1", "data"),
                edge("src_empty", "r_empty", "data"),
                edge("pos", "r_pos", "data"),
                edge("r1", "u_same", "data", source_port="rule-a"),
                edge("r1", "u_same", "data", source_port="rule-b"),
                edge("r1", "d_same", "data", source_port="rule-a", target_port="minuend"),
                edge("r1", "d_same", "data", source_port="rule-b", target_port="subtrahend"),
                edge("r1", "r_nested", "data", source_port="rule-a"),
                edge("src_main", "d_sub_unknown", "data", target_port="minuend"),
                edge("r1", "d_sub_unknown", "data", source_port="rule-a", target_port="subtrahend"),
                edge("d_sub_unknown", "buy_diff_unknown", "data"),
                edge("r1", "r_const", "data", source_port="incomputable"),
                edge("r_nested", "u_mixed", "data", source_port="nested-zero"),
                edge("r_empty", "u_mixed", "data", source_port="empty-hit"),
                edge("u_same", "u_mixed", "data"),
                edge("r_const", "u_mixed", "data", source_port="const-pass"),
                edge("u_mixed", "buy_mixed", "data"),
                edge("d_same", "buy_dup", "data"),
                edge("r_pos", "sell_pos", "data", source_port="held-ok"),
            ],
        }

        saved = s.call("POST", path + "/revisions", {"expected_revision_id": rev_id, "graph": graph})
        rev_id = saved["revision_id"]
        saved_graph = saved["graph"]
        s.call("POST", path + "/resume")
        s.call("POST", path + "/entries/entry/resume")
        s.call("PUT", path + "/entries/entry/authorization", {"environment": "live", "authorized": True})

    with scene.open() as s:
        reopened = s.call("GET", f"{path}/revisions/{rev_id}")["graph"]
        assert reopened == saved_graph
        s.call("PUT", path + "/entries/entry/authorization", {"environment": "live", "authorized": True})

        run = s.call("POST", f"{path}/entries/entry/runs", {"revision_id": rev_id})
        s.wait_run(run["run_id"], expected_status="partial")
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run['run_id']}/results")["items"]}

        assert results["src_empty"]["status"] == "succeeded" and results["src_empty"]["total"] == 0
        assert results["r_empty"]["status"] == "succeeded" and results["r_empty"]["total"] == 0
        assert [
            m["subject"]["code"] for m in s.call("GET", f"runs/{run['run_id']}/nodes/u_same/ports/out/members")["items"]
        ] == [
            "600000",
            "000001",
            "000002",
        ]
        assert [
            m["subject"]["code"] for m in s.call("GET", f"runs/{run['run_id']}/nodes/d_same/ports/out/members")["items"]
        ] == [
            "600000",
            "000001",
            "000002",
        ]
        assert results["d_sub_unknown"]["status"] == "partial"
        assert s.call("GET", f"runs/{run['run_id']}/nodes/d_sub_unknown/ports/out/members")["items"] == []
        assert [
            m["subject"]["code"]
            for m in s.call("GET", f"runs/{run['run_id']}/nodes/d_sub_unknown/ports/out/skipped-members")["items"]
        ] == ["600003"]
        assert results["buy_diff_unknown"]["status"] == "not_computable"

        (batch,) = s.call("GET", f"batches?run_id={run['run_id']}")["items"]
        assert results["buy_mixed"]["total"] == 3
        assert [
            intent["position"]["security"]["code"] for intent in batch["intents"] if intent["node_id"] == "buy_mixed"
        ] == ["600000", "000001", "000002"]
        assert all(intent["position"]["security"]["code"] != "600003" for intent in batch["intents"])
        intents_by_id = {intent["intent_id"]: intent for intent in batch["intents"]}
        buy_000002_nodes = {
            intent["node_id"]
            for intent in batch["intents"]
            if intent["action"] == "buy" and intent["position"]["security"]["code"] == "000002"
        }
        assert buy_000002_nodes == {"buy_mixed", "buy_dup"}
        plans = s.call("GET", "plans")["items"]
        assert sorted((p["side"], p["position"]["security"]["code"]) for p in plans) == [
            ("buy", "000002"),
            ("buy", "600000"),
        ]
        skips = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        skip_reasons = {
            (
                intents_by_id[sk["intent_id"]]["position"]["security"]["code"],
                intents_by_id[sk["intent_id"]]["action"],
            ): sk["reason"]
            for sk in skips
        }
        assert "冲突" in skip_reasons["000001", "buy"]
        assert "冲突" in skip_reasons["000001", "sell"]


def test_rank_score_routing_take_position_explicit_resort_and_sort_blocking_journey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002", "000003", "000004", "000005"]
    fail_all_history = {"enabled": False}
    orig_histories = scene.market_capability.histories

    def controllable_histories(
        securities: Any, spec: Any, as_of: datetime, deadline: datetime, *, stop: Any = None
    ) -> dict[Any, Any]:
        if fail_all_history["enabled"]:
            return {
                security: Problem("history_short", "全员缺少历史 K 线", subject=security) for security in securities
            }
        return orig_histories(securities, spec, as_of, deadline, stop=stop)

    monkeypatch.setattr(scene.market_capability, "histories", controllable_histories)

    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {
                "commission_rate": "0.001",
                "minimum_commission": "5",
                "transfer_fee_rate": "0",
                "stamp_tax_rate": "0.001",
                "etf_commission_rate": "0.00025",
                "etf_minimum_commission": "5",
            },
        )
        unit = s.call(
            "POST",
            "units",
            {"environment": "live", "name": "名次测试单元", "max_holdings": 1},
        )["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
        aid = s.call(
            "POST",
            "allocations",
            {
                "unit_id": unit,
                "cash": 50000,
                "account_snapshot_id": account["account_snapshot_id"],
                "lots": [],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{aid}/confirm")

        def make_formula(fid: str, name: str, expr: str, window: int = 1) -> dict[str, Any]:
            saved = s.call(
                "PUT",
                f"formulas/{fid}",
                {
                    "formula_id": fid,
                    "name": name,
                    "text": f"值:{expr};",
                    "parameters": [],
                    "outputs": [{"name": "值", "kind": "number"}],
                },
            )
            req = saved["definition"]["input_requirement"]
            inputs = (
                None
                if req["mode"] == "none"
                else {
                    "period": "day",
                    "adjustment": "none",
                    "include_in_progress": False,
                    "window": window if req["uses_recursive_window"] else None,
                }
            )
            return {
                "formula_id": fid,
                "outputs": ["值"],
                "parameters": {},
                "inputs": inputs,
            }

        last_use = make_formula("last_px", "现价", "DYNAINFO(7)", window=1)
        ma5_use = make_formula("ma5_px", "MA5", "MA(C,5)", window=5)

        wf = s.call("POST", "workflows", {"name": "名次评分与截取"})
        path = f"workflows/{wf['workflow_id']}"
        rev_id = wf["revision_id"]

        rank_le_2 = {
            "kind": "compare",
            "left": {"kind": "field", "namespace": "sort", "field": "rank"},
            "comparison": {"operator": "le", "threshold": {"kind": "constant", "value": 2}, "upper": None},
        }
        score_ge_12 = {
            "kind": "compare",
            "left": {"kind": "field", "namespace": "sort", "field": "score"},
            "comparison": {"operator": "ge", "threshold": {"kind": "constant", "value": 12}, "upper": None},
        }
        odd_ranks_group = {
            "kind": "group",
            "combine": "any",
            "items": [
                {
                    "kind": "compare",
                    "left": {"kind": "formula", "use": last_use, "output": "值"},
                    "comparison": {"operator": "eq", "threshold": {"kind": "constant", "value": px}, "upper": None},
                }
                for px in (14, 12, 10)
            ],
        }

        for bad_graph in (
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "入口"}),
                    node("src", source("auction_long")),
                    node(
                        "rt",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "r1",
                                    "name": "非法名次",
                                    "condition": {"kind": "group", "combine": "all", "items": [rank_le_2]},
                                    "custom_name": True,
                                }
                            ],
                        },
                    ),
                ],
                "edges": [
                    edge("entry", "src", "start"),
                    edge("src", "rt", "data"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "入口"}),
                    node("src", source("auction_long")),
                    node(
                        "sort_lex",
                        {
                            "kind": "sort",
                            "method": "lexicographic",
                            "terms": [
                                {
                                    "value": {"kind": "formula", "use": last_use, "output": "值"},
                                    "direction": "descending",
                                    "weight": 1,
                                },
                                {
                                    "value": {"kind": "field", "namespace": "market", "field": "open"},
                                    "direction": "ascending",
                                    "weight": 1,
                                },
                            ],
                        },
                    ),
                    node(
                        "rt",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "r1",
                                    "name": "非法评分",
                                    "condition": {"kind": "group", "combine": "all", "items": [score_ge_12]},
                                    "custom_name": True,
                                }
                            ],
                        },
                    ),
                ],
                "edges": [
                    edge("entry", "src", "start"),
                    edge("src", "sort_lex", "data"),
                    edge("sort_lex", "rt", "data"),
                ],
            },
            {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "入口"}),
                    node("src", source("auction_long")),
                    node(
                        "sort1",
                        {
                            "kind": "sort",
                            "method": "lexicographic",
                            "terms": [
                                {
                                    "value": {"kind": "formula", "use": last_use, "output": "值"},
                                    "direction": "descending",
                                    "weight": 1,
                                }
                            ],
                        },
                    ),
                    node(
                        "r1",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "show_other": True,
                            "rules": [
                                {"port_id": "r_odd", "name": "奇档", "condition": odd_ranks_group, "custom_name": True}
                            ],
                        },
                    ),
                    node("u", {"kind": "set", "operation": "union"}),
                    node(
                        "rt",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "rules": [
                                {
                                    "port_id": "r_bad",
                                    "name": "汇合后非法名次",
                                    "condition": {"kind": "group", "combine": "all", "items": [rank_le_2]},
                                    "custom_name": True,
                                }
                            ],
                        },
                    ),
                ],
                "edges": [
                    edge("entry", "src", "start"),
                    edge("src", "sort1", "data"),
                    edge("sort1", "r1", "data"),
                    edge("r1", "u", "data", "r_odd", "in"),
                    edge("r1", "u", "data", "other", "in"),
                    edge("u", "rt", "data"),
                ],
            },
        ):
            bad_resp = s.http.post(f"{path}/revisions", json={"expected_revision_id": rev_id, "graph": bad_graph})
            assert bad_resp.status_code == 422
            bad_problem = bad_resp.json()
            assert (bad_problem["code"], bad_problem["node_id"], bad_problem["field"]) == ("invalid", "rt", "value")

        def build_graph(*, resort_before_buy: bool, sort_use: dict[str, Any] = last_use) -> dict[str, Any]:
            nodes = [
                node("entry", {"kind": "trigger", "name": "主入口"}),
                node("src", source("auction_long")),
                node(
                    "sort1",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": sort_use, "output": "值"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
                node(
                    "r_odd",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "rules": [
                            {"port_id": "odd", "name": "一三五档", "condition": odd_ranks_group, "custom_name": True}
                        ],
                    },
                ),
                node("take2", {"kind": "take", "count": 2}),
                node(
                    "r_rank2",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "top2",
                                "name": "原名次前二",
                                "condition": {"kind": "group", "combine": "all", "items": [rank_le_2]},
                                "custom_name": True,
                            }
                        ],
                    },
                ),
                node("u_all", {"kind": "set", "operation": "union"}),
                node("buy", trade(unit, priority=0)),
            ]
            edges = [
                edge("entry", "src", "start"),
                edge("src", "sort1", "data"),
                edge("sort1", "r_odd", "data"),
                edge("r_odd", "take2", "data", "odd", "in"),
                edge("r_odd", "r_rank2", "data", "odd", "in"),
                edge("r_odd", "u_all", "data", "odd", "in"),
                edge("r_odd", "u_all", "data", "other", "in"),
            ]
            if resort_before_buy:
                nodes.append(
                    node(
                        "sort2",
                        {
                            "kind": "sort",
                            "method": "lexicographic",
                            "terms": [
                                {
                                    "value": {"kind": "formula", "use": sort_use, "output": "值"},
                                    "direction": "descending",
                                    "weight": 1,
                                }
                            ],
                        },
                    )
                )
                edges.extend([edge("u_all", "sort2", "data"), edge("sort2", "buy", "data")])
            else:
                edges.append(edge("u_all", "buy", "data"))
            return {"nodes": nodes, "edges": edges}

        saved1 = s.call(
            "POST",
            f"{path}/revisions",
            {"expected_revision_id": rev_id, "graph": build_graph(resort_before_buy=False)},
        )
        rev1 = saved1["revision_id"]
        saved1_graph = saved1["graph"]
        s.call("POST", f"{path}/resume")
        s.call("POST", f"{path}/entries/entry/resume")
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": True})

    with scene.open() as s:
        assert s.call("GET", f"{path}/revisions/{rev1}")["graph"] == saved1_graph
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": True})
        run1 = s.call("POST", f"{path}/entries/entry/runs", {"revision_id": rev1})
        s.wait_run(run1["run_id"], expected_status="succeeded")

        take2_items = s.call("GET", f"runs/{run1['run_id']}/nodes/take2/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"], m["score"], m["sort_node_id"]) for m in take2_items] == [
            ("000005", 1, 14.0, "sort1"),
            ("000003", 3, 12.0, "sort1"),
        ]
        rank2_top = s.call("GET", f"runs/{run1['run_id']}/nodes/r_rank2/ports/top2/members")["items"]
        rank2_other = s.call("GET", f"runs/{run1['run_id']}/nodes/r_rank2/ports/other/members")["items"]
        assert [(m["subject"]["code"], m["rank"], m["score"]) for m in rank2_top] == [("000005", 1, 14.0)]
        assert [(m["subject"]["code"], m["rank"], m["score"]) for m in rank2_other] == [
            ("000003", 3, 12.0),
            ("000001", 5, 10.0),
        ]
        plans1 = s.call("GET", "plans")["items"]
        assert [(p["side"], p["position"]["security"]["code"]) for p in plans1] == [("buy", "000001")]
        s.call("POST", f"plans/{plans1[0]['plan_id']}/cancel")

        rev2 = s.call(
            "POST",
            f"{path}/revisions",
            {"expected_revision_id": rev1, "graph": build_graph(resort_before_buy=True)},
        )["revision_id"]
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": True})
        run2 = s.call("POST", f"{path}/entries/entry/runs", {"revision_id": rev2})
        s.wait_run(run2["run_id"], expected_status="succeeded")
        sort2_items = s.call("GET", f"runs/{run2['run_id']}/nodes/sort2/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"], m["sort_node_id"]) for m in sort2_items[:2]] == [
            ("000005", 1, "sort2"),
            ("000004", 2, "sort2"),
        ]
        active_plans2 = [p for p in s.call("GET", "plans")["items"] if p["status"] == "pending"]
        assert [(p["side"], p["position"]["security"]["code"]) for p in active_plans2] == [("buy", "000005")]
        s.call("POST", f"plans/{active_plans2[0]['plan_id']}/cancel")

        rev3 = s.call(
            "POST",
            f"{path}/revisions",
            {"expected_revision_id": rev2, "graph": build_graph(resort_before_buy=True, sort_use=ma5_use)},
        )["revision_id"]
        s.call("PUT", f"{path}/entries/entry/authorization", {"environment": "live", "authorized": True})
        fail_all_history["enabled"] = True
        run3 = s.call("POST", f"{path}/entries/entry/runs", {"revision_id": rev3})
        s.wait_run(run3["run_id"], expected_status="partial")
        res3 = {r["node_id"]: r for r in s.call("GET", f"runs/{run3['run_id']}/results")["items"]}
        assert res3["sort1"]["status"] == "not_computable"
        assert res3["r_odd"]["status"] == "blocked"
        assert res3["take2"]["status"] == "blocked"
        assert res3["r_rank2"]["status"] == "blocked"
        assert res3["buy"]["status"] == "blocked"
        assert s.call("GET", f"batches?run_id={run3['run_id']}")["items"] == []


def test_inspect_returns_non_blocking_rule_warnings_and_allows_saving(tmp_path: Path) -> None:
    with Scene(tmp_path / "live").open() as s:
        s.call(
            "PUT",
            "formulas/ma_param",
            {
                "formula_id": "ma_param",
                "name": "均线参数",
                "text": "val: MA(C, N);",
                "parameters": [{"name": "N", "kind": "integer", "default": 5, "minimum": 1, "maximum": 120}],
                "outputs": [{"name": "val", "kind": "number"}],
            },
        )
        w = s.call("POST", "workflows", {"name": "遮蔽诊断"})
        path = f"workflows/{w['workflow_id']}"

        def make_use(n: int) -> dict[str, Any]:
            return {
                "formula_id": "ma_param",
                "outputs": ["val"],
                "parameters": {"N": {"kind": "constant", "value": n}},
                "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": None},
            }

        def make_rule(port_id: str, name: str, n: int, threshold: float) -> dict[str, Any]:
            return {
                "port_id": port_id,
                "name": name,
                "condition": {
                    "kind": "group",
                    "combine": "all",
                    "items": [
                        {
                            "kind": "compare",
                            "left": {"kind": "formula", "use": make_use(n), "output": "val"},
                            "comparison": {
                                "operator": "ge",
                                "threshold": {"kind": "constant", "value": threshold},
                            },
                        }
                    ],
                },
            }

        def make_graph(rules: list[dict[str, Any]]) -> dict[str, Any]:
            return {
                "nodes": [
                    node("entry", {"kind": "trigger", "name": "手动"}),
                    node("src", source("auction_long")),
                    node("rt", {"kind": "route", "match_mode": "exclusive", "rules": rules}),
                ],
                "edges": [
                    edge("entry", "src", "start"),
                    edge("src", "rt", "data", source_port="out", target_port="in"),
                ],
            }

        shadowed_graph = make_graph([make_rule("r10", "至少10", 5, 10), make_rule("r20", "至少20", 5, 20)])
        inspected = s.call("POST", f"{path}/inspect", shadowed_graph)
        assert inspected["valid"] is True
        assert inspected["issues"] == []
        assert len(inspected["warnings"]) == 1
        w0 = inspected["warnings"][0]
        assert (w0["kind"], w0["node_id"], w0["port_id"], w0["related_port_id"]) == ("shadowed", "rt", "r20", "r10")
        saved = s.call("POST", f"{path}/revisions", {"expected_revision_id": w["revision_id"], "graph": shadowed_graph})
        assert saved["revision_id"] != w["revision_id"]

        reordered_graph = make_graph([make_rule("r20", "至少20", 5, 20), make_rule("r10", "至少10", 5, 10)])
        inspected_ok = s.call("POST", f"{path}/inspect", reordered_graph)
        assert inspected_ok == {"valid": True, "issues": [], "warnings": []}

        diff_param_graph = make_graph([make_rule("r5", "5日线", 5, 10), make_rule("r20", "20日线", 20, 20)])
        assert s.call("POST", f"{path}/inspect", diff_param_graph) == {"valid": True, "issues": [], "warnings": []}
