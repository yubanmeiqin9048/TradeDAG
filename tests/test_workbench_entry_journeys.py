"""
通过离线宿主验证入口图、控制及轮次的业务结果。
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from time import monotonic, sleep

import pytest

from tests.test_workbench_journeys import Scene, source, trade


def node(node_id, config):
    if config["kind"] == "trigger":
        config = {"schedule": {"mode": "manual"}, **config}
    return {"node_id": node_id, "config": config, "x": 0, "y": 0, "enabled": True}


def edge(a, b, kind):
    return {"edge_id": f"{a}-{b}", "source_node_id": a, "target_node_id": b, "kind": kind}


def test_entry_cannot_borrow_another_input(tmp_path: Path):
    with Scene(tmp_path / "live").open() as s:
        w = s.call("POST", "workflows", {"name": "汇合"})
        graph = {
            "nodes": [
                node("first", {"kind": "trigger", "name": "甲"}),
                node("second", {"kind": "trigger", "name": "乙"}),
                node("a", source("auction_long")),
                node("b", source("morning_star")),
                node("union", {"kind": "set", "operation": "union", "primary_node_id": None}),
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
        response = s.http.post(path, json=body, headers={"Idempotency-Key": "save"})
        assert response.is_error
        failure = response.json()
        assert (failure["entry_id"], failure["node_id"], failure["edge_id"]) == ("first", "union", "b-union")
        graph["edges"].extend([edge("first", "b", "start"), edge("second", "a", "start")])
        assert s.call("POST", path, body)["graph"] == graph


def test_manual_entries_isolate_waiting_runs_and_shared_results(tmp_path: Path):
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

        def save(rev):
            return s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})["revision_id"]

        rev = save(w["revision_id"])
        controls = s.call("GET", path + "/entries")
        assert {e["entry_id"] for e in controls} == {"slow", "fast"}
        assert all(e["paused"] and not e["authorized"] for e in controls)
        s.call("POST", path + "/resume")
        s.call("PUT", path + "/authorization", {"authorized": True})

        def trigger(entry, key, revision):
            return s.http.post(
                path + f"/entries/{entry}/runs", json={"revision_id": revision}, headers={"Idempotency-Key": key}
            )

        assert trigger("slow", "paused", rev).json()["code"] == "paused"
        for entry in ("slow", "fast"):
            s.call("POST", path + f"/entries/{entry}/resume")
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
        assert trigger("slow", key, rev).json() == slow
        fast = trigger("fast", "check", new_rev).json()
        s.wait_run(fast["run_id"])

        def results(run):
            return {r["node_id"]: r for r in s.call("GET", f"runs/{run['run_id']}/results")["items"]}

        until = monotonic() + 5
        while monotonic() < until:
            states = results(slow)
            if states["pending"]["status"] == "waiting" and states["shared"]["status"] == "succeeded" and s.requests:
                break
            sleep(0.02)
        assert states["pending"]["status"] == "waiting" and states["shared"]["status"] == "succeeded"
        assert set(s.requests) == {"auction_long"}
        s.call("POST", path + "/entries/slow/pause")
        assert s.call("GET", f"runs/{slow['run_id']}")["status"] == "interrupted"
        replay = trigger("slow", rejected.request.headers["Idempotency-Key"], rev)
        assert replay.status_code == 409 and replay.json() == rejected.json()
        assert set(results(fast)) == {"shared"}
        assert results(slow)["shared"]["result_id"] != results(fast)["shared"]["result_id"]
        assert s.call("GET", path + "/runs")["total"] == 2
        assert fast["revision_id"] == new_rev and fast["entry_id"] == "fast"

        copied = s.call("POST", path + "/copy", {"name": "副本"})
        copies = s.call("GET", f"workflows/{copied['workflow_id']}/entries")
        assert {e["name"] for e in copies} == {"等待", "检查"}
        assert all(e["entry_id"] not in {"fast", "slow"} and e["paused"] and not e["authorized"] for e in copies)


def test_closed_trading_date_is_recorded_in_manual_source_result(tmp_path: Path):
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


def test_graph_save_identifies_changed_shared_paths_and_entry_lifecycle(tmp_path: Path):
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
        assert {(e["entry_id"], e["paused"], e["authorized"]) for e in s.call("GET", path + "/entries")} == {
            ("one", False, True),
            ("three", False, True),
            ("four", True, False),
        }


def test_formula_save_fixes_all_current_entries_and_preserves_old_run_and_plan(tmp_path: Path):
    with Scene(tmp_path / "live").open() as s:
        unit = s.setup_unit("交易", 6000)
        use = s.formula("1")
        sort = {"kind": "sort", "method": "single", "terms": [{"use": use, "direction": "descending", "weight": 1}]}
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
        # 同一轮的交易路径已产生计划，独立观察路径仍在等待来源。
        s.pending.add("morning_star")
        rid = s.run(wid, rev, wait=False, entry="one")
        until = monotonic() + 8
        while not (plans := s.call("GET", "plans")["items"]) and monotonic() < until:
            sleep(0.025)
        (plan,) = plans
        run = s.call("GET", f"runs/{rid}")
        assert run["status"] == "running" and plan["status"] == "pending"
        path = f"workflows/{wid}"
        graph = s.call("GET", f"{path}/revisions/{rev}")["graph"]
        next(n for n in graph["nodes"] if n["node_id"] == "take")["config"]["count"] = 2
        saved = s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})
        assert {i["entry_id"] for i in saved["affected_entries"]} == {"one", "two"}
        definition = s.call("GET", "formulas/value")
        formula_preview = s.call("GET", "formulas/value/impact")
        definition["text"] = "值:2;"
        headers = {"Idempotency-Key": "change-value"}
        response = s.http.put("formulas/value", json=definition, headers=headers)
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
        for run_id, expected_text, expected_revision in (
            (rid, "值:1;", rev),
            (new_run, "值:2;", saved["revision_id"]),
        ):
            result = next(r for r in s.call("GET", f"runs/{run_id}/results")["items"] if r["node_id"] == "sort")
            (snapshot,) = result["snapshot_ids"]
            assert s.call("GET", f"snapshots/{snapshot}")["definition"]["text"] == expected_text
            assert s.call("GET", f"runs/{run_id}")["revision_id"] == expected_revision
        # 第二张图删除所有节点后，同一公式保存回执仍定位到当时的入口。
        other = s.call("GET", f"workflows/{second}")
        s.call(
            "POST",
            f"workflows/{second}/revisions",
            {
                "expected_revision_id": other["revision_id"],
                "graph": {"nodes": [], "edges": []},
            },
        )
        assert s.http.put("formulas/value", json=definition, headers=headers).json() == receipt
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


def test_competing_http_revisions_and_start_observe_one_complete_graph(tmp_path: Path):
    with Scene(tmp_path / "live").open() as s:
        use = s.formula("8")
        sort = {"kind": "sort", "method": "single", "terms": [{"use": use, "direction": "ascending", "weight": 1}]}
        wid, rev = s.graph({"source": source("auction_long")}, [])
        path = f"workflows/{wid}"
        start_path = path + "/entries/entry/runs"
        original = s.call("GET", f"{path}/revisions/{rev}")["graph"]
        barrier = Barrier(3)

        def submit(operation):
            barrier.wait(timeout=10)
            headers = {"Idempotency-Key": operation}
            if operation == "start":
                return s.http.post(start_path, json={"revision_id": rev}, headers=headers)
            graph = {
                "nodes": [*original["nodes"], node(operation, sort)],
                "edges": [*original["edges"], edge("source", operation, "data")],
            }
            return s.http.post(path + "/revisions", json={"expected_revision_id": rev, "graph": graph}, headers=headers)

        with ThreadPoolExecutor(max_workers=3) as pool:
            start, first, second = pool.map(submit, ["start", "sort-a", "sort-b"])
        winner, loser = sorted([first, second], key=lambda response: response.status_code)
        assert winner.is_success and loser.status_code == 409
        saved = winner.json()
        conflict = loser.json()
        assert (
            conflict["code"],
            conflict["workflow_id"],
            conflict["expected_revision_id"],
            conflict["current_revision_id"],
        ) == ("revision_conflict", wid, rev, saved["revision_id"])
        if start.is_success:
            run = start.json()
            s.wait_run(run["run_id"])
            assert run["revision_id"] == rev and run["node_ids"] == ["source"]
            assert all(not r["snapshot_ids"] for r in s.call("GET", f"runs/{run['run_id']}/results")["items"])
        else:
            assert start.status_code == 409 and start.json()["current_revision_id"] == saved["revision_id"]
        rid = s.run(wid, saved["revision_id"])
        sort_id = winner.request.headers["Idempotency-Key"]
        result = next(r for r in s.call("GET", f"runs/{rid}/results")["items"] if r["node_id"] == sort_id)
        (snapshot,) = result["snapshot_ids"]
        assert s.call("GET", f"snapshots/{snapshot}")["definition"]["text"] == "值:8;"
        assert s.call("GET", f"runs/{rid}")["node_ids"] == ["source", sort_id]


@pytest.mark.parametrize("automatic", [False, True])
def test_authorized_workflow_only_calculates_unpermitted_entry_trades(tmp_path: Path, automatic: bool):
    with Scene(tmp_path / "live").open() as s:
        unit = s.setup_unit("买入观察", 6000)
        w = s.call("POST", "workflows", {"name": "买入分析"})
        path = f"workflows/{w['workflow_id']}"
        graph = {
            "nodes": [
                node(
                    "entry",
                    {
                        "kind": "trigger",
                        "name": "检查",
                        "schedule": {"mode": "daily", "at": "10:00:01"} if automatic else {"mode": "manual"},
                    },
                ),
                node("source", source("auction_long")),
                node("buy", trade(unit)),
            ],
            "edges": [edge("entry", "source", "start"), edge("source", "buy", "data")],
        }
        revision = s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        s.call("POST", path + "/resume")
        s.call("PUT", path + "/authorization", {"authorized": True})
        s.call("POST", path + "/entries/entry/resume")
        if automatic:
            _wait_for_tick(s, s.clock.at + timedelta(seconds=1))
            (run,) = s.call("GET", path + "/runs")["items"]
        else:
            run = s.call("POST", path + "/entries/entry/runs", {"revision_id": revision["revision_id"]})
        s.wait_run(run["run_id"])
        result = next(r for r in s.call("GET", f"runs/{run['run_id']}/results")["items"] if r["node_id"] == "buy")
        assert (result["status"], result["total"]) == ("succeeded", 2)
        assert result["submission_problem"]["code"] == "unauthorized"
        assert s.call("GET", "plans")["total"] == 0 and not s.window.commands


def _wait_for_tick(s: Scene, at: datetime) -> None:
    s.clock.at = at
    until = monotonic() + 8
    while monotonic() < until:
        status = next(v for v in s.call("GET", "status") if v["service"] == "scheduler")
        if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == at:
            assert status["state"] == "available", status
            return
        sleep(0.025)
    raise AssertionError(f"宿主未检查 {at}")


def test_daily_entry_runs_at_its_beijing_second(tmp_path: Path):
    with Scene(tmp_path / "live").open() as s:
        start = s.clock.at
        unit = s.setup_unit("观察", 6000)
        w = s.call("POST", "workflows", {"name": "每日检查"})
        path = f"workflows/{w['workflow_id']}"
        schedule = {"mode": "daily", "at": "10:00:30"}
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
        (entry,) = s.call("GET", path + "/entries")
        due = start + timedelta(seconds=30)
        assert entry["schedule"] == schedule
        assert entry["next_scheduled_at"] == due.isoformat()
        actual = (due + timedelta(milliseconds=350)).astimezone(UTC)
        _wait_for_tick(s, actual)
        (run,) = s.call("GET", path + "/runs")["items"]
        assert (datetime.fromisoformat(run["scheduled_at"]), datetime.fromisoformat(run["started_at"])) == (due, actual)
        s.wait_run(run["run_id"])
        rev = s.call("GET", path)["revision_id"]
        s.call("POST", path + "/revisions", {"expected_revision_id": rev, "graph": graph})
        _wait_for_tick(s, due + timedelta(milliseconds=875))
        assert s.call("GET", path + "/runs")["total"] == 1
        assert s.call("GET", path + "/entries")[0]["skip_count"] == 0


def test_interval_positions_keep_running_while_daily_source_waits(tmp_path: Path):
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
                node("buy", {"kind": "trigger", "name": "等待来源", "schedule": {"mode": "daily", "at": "10:00:05"}}),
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
        _wait_for_tick(s, start + timedelta(seconds=5))
        runs = {r["entry_id"]: r for r in s.call("GET", path + "/runs")["items"]}
        assert set(runs) == {"buy", "sell"}
        s.wait_run(runs["sell"]["run_id"])
        assert s.call("GET", "runs/" + runs["buy"]["run_id"])["status"] == "running"
        # 等待中的入口改为同一间隔；当前格点已处理，新修订只从未来格点接纳。
        graph["nodes"][0]["config"]["schedule"] = schedule
        s.call("POST", path + "/revisions", {"expected_revision_id": rev["revision_id"], "graph": graph})
        _wait_for_tick(s, start + timedelta(seconds=35))
        assert s.call("GET", path + "/runs")["total"] == 3
        buy, sell = s.call("GET", path + "/entries")
        assert buy["current_run_id"] == runs["buy"]["run_id"]
        skipped = buy["latest_skip"]
        assert skipped["reason"] == "busy" and skipped["current_run_id"] == buy["current_run_id"]
        assert skipped["scheduled_at"] == (start + timedelta(seconds=35)).isoformat()
        assert sell["skip_count"] == 0
        assert sell["next_scheduled_at"] == start.replace(hour=13, minute=0, second=7).isoformat()
        for at in [start + timedelta(seconds=65), start.replace(hour=12), start.replace(hour=13)]:
            _wait_for_tick(s, at)
            assert s.call("GET", path + "/runs")["total"] == 3
        _wait_for_tick(s, start.replace(hour=13, second=7))
        assert s.call("GET", path + "/runs")["total"] == 5
    scene.clock.at = start.replace(hour=13, second=38)
    with scene.open() as s:
        assert s.call("GET", path + "/runs")["total"] == 5
        (skip,) = s.call("GET", path + "/entries/buy/skips")["items"]
        assert skip == skipped
        _wait_for_tick(s, start.replace(hour=13, second=39))
        gap = s.call("GET", path + "/entries")[1]["last_unchecked"]
        assert gap["start"] == start.replace(hour=13, second=8).isoformat()
        assert gap["end"] == start.replace(hour=13, second=39).isoformat()
        assert s.call("GET", path + "/runs")["total"] == 5
        _wait_for_tick(s, start.replace(hour=14))
        manual = s.call("POST", path + "/entries/sell/runs", {"revision_id": s.call("GET", path)["revision_id"]})
        assert manual["scheduled_at"] is None


def test_schedule_validation_and_calendar_coverage(tmp_path: Path):
    with Scene(tmp_path / "live").open() as s:
        start = s.clock.at
        w = s.call("POST", "workflows", {"name": "日历"})
        path = f"workflows/{w['workflow_id']}"
        schedule = {"mode": "interval", "seconds": 30, "windows": [{"start": "13:00:30", "end": "11:29:30"}]}
        graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "持仓检查", "schedule": schedule}),
                node("src", source("auction_long")),
            ],
            "edges": [edge("entry", "src", "start")],
        }
        invalid = s.http.post(path + "/validate", json=graph, headers={"Idempotency-Key": "window"})
        assert invalid.status_code == 422 and invalid.json()["node_id"] == "entry"
        schedule["windows"] = [{"start": "11:29:30", "end": "13:00:30"}]
        s.call("POST", path + "/revisions", {"expected_revision_id": w["revision_id"], "graph": graph})
        s.call("POST", path + "/resume")
        s.call("POST", path + "/entries/entry/resume")
        _wait_for_tick(s, start.replace(hour=11, minute=30))
        assert s.call("GET", path + "/entries")[0]["next_scheduled_at"] == start.replace(hour=13).isoformat()
        saturday = start.replace(hour=11, minute=29, second=30) + timedelta(days=1)
        _wait_for_tick(s, saturday)
        (entry,) = s.call("GET", path + "/entries")
        assert entry["next_scheduled_at"] == (saturday + timedelta(days=2)).isoformat()
        assert entry["latest_skip"] is None and s.call("GET", path + "/runs")["total"] == 0
        _wait_for_tick(s, start.replace(year=2099, hour=11, minute=29, second=30))
        (entry,) = s.call("GET", path + "/entries")
        assert "交易日历" in entry["schedule_problem"] and entry["next_scheduled_at"] is None
        assert entry["latest_skip"]["reason"] == "calendar_unknown"
        assert s.call("GET", path + "/runs")["total"] == 0
