from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import Mock
from uuid import uuid4

import pytest

from tests.support.scenes import Scene
from tradedag.formula.models import ConstantValue, FieldRefValue
from tradedag.kernel.tx import UnitOfWork
from tradedag.kernel.types import Rejected
from tradedag.platform.db.cluster import DATABASE_NAME, SCHEMA_VERSION, FormatError, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.workflow.graph import analyze, revision_impact
from tradedag.workflow.models import (
    CanvasAnnotation,
    Edge,
    Graph,
    ManualSchedule,
    Node,
    Pricing,
    SourceNode,
    TradeNode,
    TradeRule,
    TradeSizing,
    TriggerNode,
    WorkflowDraft,
    WorkflowDraftState,
)
from tradedag.workflow.service import WorkflowService

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 10, 9, 30, 0, tzinfo=BEIJING)


def _valid_graph(*, src_name: str = "", src_x: float = 240.0, src_y: float = 80.0) -> Graph:
    return Graph(
        nodes=(
            Node("n-entry", 40.0, 80.0, True, TriggerNode("trigger", "早盘入口", ManualSchedule("manual"))),
            Node("n-src", src_x, src_y, True, SourceNode("source", "niulai", "a"), name=src_name),
        ),
        edges=(Edge("e-1", "n-entry", "start", "n-src", "start", "start"),),
    )


def _incomplete_graph(*, node_name: str = "草稿买入") -> Graph:
    return Graph(
        nodes=(
            Node("n-entry", 40.0, 80.0, True, TriggerNode("trigger", "早盘入口", ManualSchedule("manual"))),
            Node(
                "n-buy",
                300.0,
                80.0,
                True,
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    (),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close"))),
                ),
                name=node_name,
            ),
        ),
        edges=(),
    )


def _snapshot_files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def test_schema_version_is_22_and_v21_database_is_refused_untouched(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 25
    db_dir = tmp_path / "wb"
    WorkbenchDatabase.initialize(db_dir, components=ALL_SCHEMA_COMPONENTS)

    with sqlite3.connect(db_dir / DATABASE_NAME) as conn:
        conn.execute("PRAGMA user_version=21")

    before = _snapshot_files(db_dir)
    with pytest.raises(FormatError, match="版本 21"):
        WorkbenchDatabase.open(db_dir, components=ALL_SCHEMA_COMPONENTS)
    assert _snapshot_files(db_dir) == before


def test_node_name_and_layout_changes_do_not_change_wiring_or_entry_impact(
    workflow_setup: tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock],
) -> None:
    commands = workflow_setup[0]
    wf = commands.create("测试策略")
    g1 = _valid_graph(src_name="早盘来源", src_x=240.0, src_y=80.0)
    saved1 = commands.save(wf.workflow_id, wf.revision_id, g1)

    g2 = _valid_graph(src_name="重命名后的来源", src_x=620.0, src_y=260.0)
    steps1 = analyze(g1)
    steps2 = analyze(g2)
    assert [s.node.node_id for s in steps1] == [s.node.node_id for s in steps2]
    assert [s.inputs for s in steps1] == [s.inputs for s in steps2]
    assert revision_impact(wf, g1, g2, steps2) == ()

    saved2 = commands.save(wf.workflow_id, saved1.revision_id, g2)
    assert saved2.affected_entries == ()
    reloaded = commands.get_revision(wf.workflow_id, saved2.revision_id)
    src_node = next(n for n in reloaded.graph.nodes if n.node_id == "n-src")
    assert src_node.name == "重命名后的来源"


def test_draft_autosave_ordering_discard_and_formal_save_semantics(
    workflow_setup: tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock],
) -> None:
    commands, _, _, _, _, _, _, clock = workflow_setup
    clock.now.return_value = NOW
    wf = commands.create("草稿测试")
    saved_formal = commands.save(wf.workflow_id, wf.revision_id, _valid_graph())
    formal_rev = saved_formal.revision_id

    initial = commands.get_draft(wf.workflow_id)
    assert initial == WorkflowDraftState(wf.workflow_id, 0, None)
    assert commands.get_workflow(wf.workflow_id).has_draft is False

    incomplete_v2 = _incomplete_graph(node_name="版本二")
    draft_v2 = commands.save_draft(wf.workflow_id, formal_rev, 2, incomplete_v2)
    assert isinstance(draft_v2, WorkflowDraft)
    assert draft_v2.draft_version == 2
    assert draft_v2.base_revision_id == formal_rev
    assert commands.get_workflow(wf.workflow_id).revision_id == formal_rev
    assert commands.get_workflow(wf.workflow_id).has_draft is True

    with pytest.raises(Rejected) as stale_err:
        commands.save_draft(wf.workflow_id, formal_rev, 1, _incomplete_graph(node_name="迟到版本一"))
    assert stale_err.value.problem.code == "revision_conflict"
    assert stale_err.value.problem.current_draft_version == 2

    state = commands.get_draft(wf.workflow_id)
    assert state.draft is not None
    assert state.draft.graph == incomplete_v2

    clock.now.return_value = NOW + timedelta(seconds=5)
    discarded = commands.discard_draft(wf.workflow_id, draft_version=3)
    assert discarded == WorkflowDraftState(wf.workflow_id, 3, None)
    assert commands.get_workflow(wf.workflow_id).has_draft is False

    with pytest.raises(Rejected) as resurrect_err:
        commands.save_draft(wf.workflow_id, formal_rev, 3, _incomplete_graph(node_name="试图复活"))
    assert resurrect_err.value.problem.code == "revision_conflict"
    assert commands.get_draft(wf.workflow_id).draft is None

    draft_v4 = commands.save_draft(wf.workflow_id, formal_rev, 4, _incomplete_graph(node_name="重开后新草稿"))
    assert draft_v4.draft_version == 4

    with pytest.raises(Rejected):
        commands.save(wf.workflow_id, formal_rev, _incomplete_graph(), draft_version=4)
    assert commands.get_draft(wf.workflow_id).draft is not None
    assert commands.get_draft(wf.workflow_id).draft_version == 4

    with pytest.raises(Rejected) as conflict_err:
        commands.save(wf.workflow_id, "wrong-rev", _valid_graph(src_name="冲突"), draft_version=4)
    assert conflict_err.value.problem.code == "revision_conflict"
    assert commands.get_draft(wf.workflow_id).draft is not None
    assert commands.get_draft(wf.workflow_id).draft_version == 4

    draft_v5 = commands.save_draft(wf.workflow_id, formal_rev, 5, _incomplete_graph(node_name="更新中的草稿"))
    assert draft_v5.draft_version == 5
    saved_v4 = commands.save(wf.workflow_id, formal_rev, _valid_graph(src_name="正式四"), draft_version=4)
    state_after_old_save = commands.get_draft(wf.workflow_id)
    assert state_after_old_save.draft is not None
    assert state_after_old_save.draft_version == 5

    saved_v5 = commands.save(
        wf.workflow_id,
        saved_v4.revision_id,
        replace(_valid_graph(src_name="正式五")),
        draft_version=5,
    )
    assert saved_v5.revision_id != saved_v4.revision_id
    cleared = commands.get_draft(wf.workflow_id)
    assert cleared == WorkflowDraftState(wf.workflow_id, 5, None)
    assert commands.get_workflow(wf.workflow_id).has_draft is False

    with pytest.raises(Rejected) as late_after_save:
        commands.save_draft(wf.workflow_id, formal_rev, 5, _incomplete_graph(node_name="保存后迟到"))
    assert late_after_save.value.problem.code == "revision_conflict"


def _formula_route_graph(
    formula_id: str,
    *,
    param_p: float,
    route_name: str,
    src_strategy: str = "morning_star",
) -> dict[str, object]:
    return {
        "nodes": [
            {
                "node_id": "n-entry",
                "x": 40,
                "y": 80,
                "enabled": True,
                "name": "早盘触发",
                "config": {
                    "kind": "trigger",
                    "name": "手动入口",
                    "schedule": {"mode": "manual"},
                    "run_seconds": 300,
                    "result_seconds": 60,
                    "plan_seconds": 60,
                },
            },
            {
                "node_id": "n-src",
                "x": 280,
                "y": 80,
                "enabled": True,
                "name": "早盘来源",
                "config": {"kind": "source", "plugin_id": "niulai", "strategy_id": src_strategy},
            },
            {
                "node_id": "n-route",
                "x": 540,
                "y": 80,
                "enabled": True,
                "name": route_name,
                "config": {
                    "kind": "route",
                    "match_mode": "exclusive",
                    "show_other": True,
                    "show_incomputable": False,
                    "rules": [
                        {
                            "port_id": "rule-pass",
                            "name": "满足涨幅",
                            "condition": {
                                "kind": "group",
                                "combine": "all",
                                "items": [
                                    {
                                        "kind": "compare",
                                        "left": {
                                            "kind": "formula",
                                            "use": {
                                                "formula_id": formula_id,
                                                "outputs": ["PASS"],
                                                "parameters": {"P": {"kind": "constant", "value": param_p}},
                                                "inputs": {
                                                    "period": "day",
                                                    "adjustment": "forward",
                                                    "include_in_progress": True,
                                                    "window": 60,
                                                },
                                            },
                                            "output": "PASS",
                                        },
                                        "comparison": {
                                            "operator": "eq",
                                            "threshold": {"kind": "constant", "value": 1},
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                },
            },
        ],
        "edges": [
            {
                "edge_id": "e-1",
                "source_node_id": "n-entry",
                "source_port_id": "start",
                "target_node_id": "n-src",
                "target_port_id": "start",
                "kind": "start",
            },
            {
                "edge_id": "e-2",
                "source_node_id": "n-src",
                "source_port_id": "out",
                "target_node_id": "n-route",
                "target_port_id": "in",
                "kind": "data",
            },
        ],
    }


def _incomplete_graph_payload(node_name: str) -> dict[str, object]:
    return {
        "nodes": [
            {
                "node_id": "n-entry",
                "x": 40,
                "y": 80,
                "enabled": True,
                "name": "",
                "config": {
                    "kind": "trigger",
                    "name": "草稿入口",
                    "schedule": {"mode": "manual"},
                    "run_seconds": 300,
                    "result_seconds": 60,
                    "plan_seconds": 60,
                },
            },
            {
                "node_id": "n-buy-draft",
                "x": 360,
                "y": 80,
                "enabled": True,
                "name": node_name,
                "config": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
                    "rule": {
                        "priority": 1,
                        "pricing": {
                            "mode": "value",
                            "value": {"kind": "field", "namespace": "market", "field": "previous_close"},
                        },
                        "confirmation": "manual",
                        "opening_auction": False,
                        "closing_auction": False,
                        "pre_submit": False,
                    },
                },
            },
        ],
        "edges": [],
    }


def _wait_run_terminal(http, run_id: str, *, timeout: float = 5.0) -> dict[str, object]:
    deadline = monotonic() + timeout
    last: dict[str, object] = {}
    while monotonic() < deadline:
        resp = http.get(f"runs/{run_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["status"] != "running":
            return last
        sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish: {last}")


def test_http_node_types_categories_and_draft_lifecycle_across_reopen(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb")
    with scene.open():
        http = scene.http
        assert http.get("node-types").status_code == 404
        types_resp = http.get("field-catalog")
        assert types_resp.status_code == 200
        items = types_resp.json()["node_types"]
        assert len(items) == 15
        assert len({item["kind"] for item in items}) == 15
        assert all("preset" not in item for item in items)
        by_kind = {item["kind"]: item["category"] for item in items}
        assert by_kind["trigger"] == "trigger"
        assert by_kind["source"] == "fetch"
        assert by_kind["watchlist"] == "fetch"
        assert by_kind["positions"] == "fetch"
        assert by_kind["open_orders"] == "fetch"
        assert by_kind["route"] == "process"
        assert by_kind["set"] == "process"
        assert by_kind["sort"] == "process"
        assert by_kind["take"] == "process"
        trigger_entries = [(item["kind"], item["name"]) for item in items if item["category"] == "trigger"]
        assert trigger_entries == [("trigger", "触发入口")]
        fetch_entries = [(item["kind"], item["name"]) for item in items if item["category"] == "fetch"]
        assert fetch_entries == [
            ("source", "选股来源"),
            ("watchlist", "读取股票池"),
            ("positions", "读取持仓"),
            ("open_orders", "在途委托"),
            ("securities", "指定股票"),
        ]
        action_entries = [(item["kind"], item["name"]) for item in items if item["category"] == "action"]
        assert action_entries == [
            ("watchlist_write", "写入股票池"),
            ("trade", "交易"),
            ("cancel", "撤单"),
            ("position_limit", "设置单元仓位"),
        ]

        wf = http.post("workflows", json={"name": "草稿工坊"}).json()
        wid = wf["workflow_id"]
        r0 = wf["revision_id"]

        init_draft = http.get(f"workflows/{wid}/draft")
        assert init_draft.status_code == 200
        assert init_draft.json() == {"workflow_id": wid, "draft_version": 0, "draft": None}

        put_v2 = http.put(
            f"workflows/{wid}/draft",
            json={"base_revision_id": r0, "draft_version": 2, "graph": _incomplete_graph_payload("版本二草稿")},
        )
        assert put_v2.status_code == 200
        assert put_v2.json()["draft_version"] == 2
        assert http.get(f"workflows/{wid}").json()["revision_id"] == r0
        assert http.get(f"workflows/{wid}").json()["has_draft"] is True

        stale_v1 = http.put(
            f"workflows/{wid}/draft",
            json={"base_revision_id": r0, "draft_version": 1, "graph": _incomplete_graph_payload("迟到旧版本")},
        )
        assert stale_v1.status_code == 409
        assert stale_v1.json()["code"] == "revision_conflict"
        assert stale_v1.json()["current_draft_version"] == 2

    with scene.open():
        http = scene.http
        restored = http.get(f"workflows/{wid}/draft")
        assert restored.status_code == 200
        body = restored.json()
        assert body["draft_version"] == 2
        assert body["draft"] is not None
        assert body["draft"]["graph"]["nodes"][1]["name"] == "版本二草稿"

        discarded = http.delete(f"workflows/{wid}/draft", params={"draft_version": 3})
        assert discarded.status_code == 200
        assert discarded.json() == {"workflow_id": wid, "draft_version": 3, "draft": None}
        assert http.get(f"workflows/{wid}").json()["has_draft"] is False

        late_resurrect = http.put(
            f"workflows/{wid}/draft",
            json={"base_revision_id": r0, "draft_version": 3, "graph": _incomplete_graph_payload("迟到复活")},
        )
        assert late_resurrect.status_code == 409
        assert http.get(f"workflows/{wid}/draft").json()["draft"] is None

        reedit_v4 = http.put(
            f"workflows/{wid}/draft",
            json={"base_revision_id": r0, "draft_version": 4, "graph": _incomplete_graph_payload("重新编辑")},
        )
        assert reedit_v4.status_code == 200

        invalid_save = http.post(
            f"workflows/{wid}/revisions",
            json={"expected_revision_id": r0, "graph": _incomplete_graph_payload("非法保存"), "draft_version": 4},
        )
        assert invalid_save.status_code == 422
        assert http.get(f"workflows/{wid}/draft").json()["draft"]["draft_version"] == 4

        valid_graph = {
            "nodes": [
                {
                    "node_id": "n-entry",
                    "x": 40,
                    "y": 80,
                    "enabled": True,
                    "name": "",
                    "config": {
                        "kind": "trigger",
                        "name": "手动入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 300,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                },
                {
                    "node_id": "n-src",
                    "x": 280,
                    "y": 80,
                    "enabled": True,
                    "name": "自定义来源名",
                    "config": {"kind": "source", "plugin_id": "niulai", "strategy_id": "morning_star"},
                },
            ],
            "edges": [
                {
                    "edge_id": "e-1",
                    "source_node_id": "n-entry",
                    "source_port_id": "start",
                    "target_node_id": "n-src",
                    "target_port_id": "start",
                    "kind": "start",
                }
            ],
        }

        conflict_save = http.post(
            f"workflows/{wid}/revisions",
            json={"expected_revision_id": "rev-stale", "graph": valid_graph, "draft_version": 4},
        )
        assert conflict_save.status_code == 409
        assert http.get(f"workflows/{wid}/draft").json()["draft"]["draft_version"] == 4

        newer_v5 = http.put(
            f"workflows/{wid}/draft",
            json={"base_revision_id": r0, "draft_version": 5, "graph": _incomplete_graph_payload("更新草稿五")},
        )
        assert newer_v5.status_code == 200

        save_v4 = http.post(
            f"workflows/{wid}/revisions",
            json={"expected_revision_id": r0, "graph": valid_graph, "draft_version": 4},
        )
        assert save_v4.status_code == 200
        r1 = save_v4.json()["revision_id"]
        assert http.get(f"workflows/{wid}/draft").json()["draft"]["draft_version"] == 5

        save_v5 = http.post(
            f"workflows/{wid}/revisions",
            json={"expected_revision_id": r1, "graph": valid_graph, "draft_version": 5},
        )
        assert save_v5.status_code == 200
        assert http.get(f"workflows/{wid}/draft").json() == {
            "workflow_id": wid,
            "draft_version": 5,
            "draft": None,
        }


def test_http_hot_save_formula_revalidation_immediate_run_and_concurrent_revisions(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb")
    formula_id = "fm-hot-save"
    with scene.open():
        http = scene.http
        param_spec = {"name": "P", "kind": "number", "default": 0.0, "minimum": -100.0, "maximum": 100.0}
        f_create = http.put(
            f"formulas/{formula_id}",
            json={
                "formula_id": formula_id,
                "name": "涨幅门槛",
                "text": "GAIN := (DYNAINFO(7) - DYNAINFO(3)) / DYNAINFO(3) * 100;\nPASS: GAIN >= P;",
                "parameters": [param_spec],
                "outputs": [{"name": "PASS", "kind": "signal"}],
            },
        )
        assert f_create.status_code == 200, f_create.text

        wf = http.post("workflows", json={"name": "热更新验证"}).json()
        wid = wf["workflow_id"]
        r1_resp = http.post(
            f"workflows/{wid}/revisions",
            json={
                "expected_revision_id": wf["revision_id"],
                "graph": _formula_route_graph(formula_id, param_p=0.0, route_name="旧筛选"),
            },
        )
        assert r1_resp.status_code == 200
        r1 = r1_resp.json()["revision_id"]

        assert http.post(f"workflows/{wid}/resume").status_code == 200
        assert http.post(f"workflows/{wid}/entries/n-entry/resume").status_code == 200

        assert (
            http.put(
                f"workflows/{wid}/draft",
                json={"base_revision_id": r1, "draft_version": 1, "graph": _incomplete_graph_payload("未保存草稿")},
            ).status_code
            == 200
        )

        scene.pending.add("morning_star")
        run1_resp = http.post(
            f"workflows/{wid}/entries/n-entry/runs",
            headers={"Idempotency-Key": uuid4().hex},
            json={"revision_id": r1},
        )
        assert run1_resp.status_code == 200
        run1 = run1_resp.json()
        run1_id = run1["run_id"]
        assert run1["revision_id"] == r1

        bad_formula = http.put(
            f"formulas/{formula_id}",
            json={
                "formula_id": formula_id,
                "name": "涨幅门槛",
                "text": "GAIN := (DYNAINFO(7) - DYNAINFO(3)) / DYNAINFO(3) * 100;\nOTHER: GAIN >= P;",
                "parameters": [param_spec],
                "outputs": [{"name": "OTHER", "kind": "signal"}],
            },
        )
        assert bad_formula.status_code == 409
        assert bad_formula.json()["code"] == "reference_conflict"

        new_formula = http.put(
            f"formulas/{formula_id}",
            json={
                "formula_id": formula_id,
                "name": "涨幅门槛",
                "text": "GAIN := (DYNAINFO(7) - DYNAINFO(3)) / DYNAINFO(3) * 100;\nPASS: GAIN >= P + 50;",
                "parameters": [param_spec],
                "outputs": [{"name": "PASS", "kind": "signal"}],
            },
        )
        assert new_formula.status_code == 200, new_formula.text

        r2_resp = http.post(
            f"workflows/{wid}/revisions",
            json={
                "expected_revision_id": r1,
                "graph": _formula_route_graph(formula_id, param_p=5.0, route_name="新筛选"),
            },
        )
        assert r2_resp.status_code == 200
        r2 = r2_resp.json()["revision_id"]
        assert r2 != r1

        scene.pending.discard("morning_star")
        scene.advance(scene.clock.at + timedelta(seconds=12))
        done1 = _wait_run_terminal(http, run1_id)
        assert done1["status"] == "succeeded"
        assert done1["revision_id"] == r1

        results1 = {item["node_id"]: item for item in http.get(f"runs/{run1_id}/results").json()["items"]}
        route1 = results1["n-route"]
        ports1 = {p["port_id"]: p["total"] for p in route1["ports"]}
        assert ports1["rule-pass"] == 1
        assert ports1["other"] == 0
        snap1_id = route1["snapshot_ids"][0]
        snap1 = http.get(f"snapshots/{snap1_id}").json()
        assert "GAIN >= P;" in snap1["definition"]["text"]
        assert snap1["use"]["parameters"]["P"]["value"] == 0.0

        run2_resp = http.post(
            f"workflows/{wid}/entries/n-entry/runs",
            headers={"Idempotency-Key": uuid4().hex},
            json={"revision_id": r2},
        )
        assert run2_resp.status_code == 200
        run2_id = run2_resp.json()["run_id"]
        done2 = _wait_run_terminal(http, run2_id)
        assert done2["status"] == "succeeded"
        assert done2["revision_id"] == r2

        results2 = {item["node_id"]: item for item in http.get(f"runs/{run2_id}/results").json()["items"]}
        route2 = results2["n-route"]
        ports2 = {p["port_id"]: p["total"] for p in route2["ports"]}
        assert ports2["rule-pass"] == 0
        assert ports2["other"] == 1
        snap2_id = route2["snapshot_ids"][0]
        snap2 = http.get(f"snapshots/{snap2_id}").json()
        assert "P + 50" in snap2["definition"]["text"]
        assert snap2["use"]["parameters"]["P"]["value"] == 5.0

    with scene.open():
        http = scene.http
        old_rev = http.get(f"workflows/{wid}/revisions/{r1}").json()
        route_node = next(n for n in old_rev["graph"]["nodes"] if n["node_id"] == "n-route")
        assert route_node["name"] == "旧筛选"
        old_snap = http.get(f"snapshots/{snap1_id}").json()
        assert "GAIN >= P;" in old_snap["definition"]["text"]


def test_graph_annotations_persist_across_revisions_drafts_and_copy(
    workflow_setup: tuple[WorkflowService, UnitOfWork, Mock, Mock, Mock, Mock, Mock, Mock],
) -> None:
    commands = workflow_setup[0]
    wf = commands.create("分组注释策略")
    ann_group = CanvasAnnotation(
        annotation_id="ann-group-1",
        kind="group",
        x=16.0,
        y=24.0,
        width=520.0,
        height=240.0,
        title="早盘竞价开仓",
        body="09:25 触发选股并筛选",
        color="indigo",
    )
    ann_note = CanvasAnnotation(
        annotation_id="ann-note-1",
        kind="note",
        x=560.0,
        y=40.0,
        width=220.0,
        height=120.0,
        title="风控提示",
        body="单股仓位不超过 20%",
        color="amber",
    )
    g1 = _valid_graph()
    g2 = replace(g1, annotations=(ann_group, ann_note))

    saved1 = commands.save(wf.workflow_id, wf.revision_id, g1)
    assert revision_impact(wf, g1, g2, analyze(g2)) == ()

    draft = commands.save_draft(wf.workflow_id, saved1.revision_id, 1, g2)
    assert draft.graph.annotations == (ann_group, ann_note)

    saved2 = commands.save(wf.workflow_id, saved1.revision_id, g2, draft_version=1)
    reloaded = commands.get_revision(wf.workflow_id, saved2.revision_id)
    assert reloaded.graph.annotations == (ann_group, ann_note)

    copied = commands.copy(wf.workflow_id, "分组注释策略副本")
    copied_rev = commands.get_revision(copied.workflow_id, copied.revision_id)
    assert copied_rev.graph.annotations == (ann_group, ann_note)
