from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from typing import Any

from app.plugin_api.sources import SourceObservation
from contracts.common import BEIJING, Security
from storage.database import DATABASE_NAME, SCHEMA_VERSION
from storage.registry import expected_tables
from tests.test_mixed_workflows import _sim_unit
from tests.test_trading_journeys import Scene


def _wait_for(scene: Scene, predicate: Callable[[], bool], *, timeout: float = 8.0) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        scene.wake_scheduler()
        sleep(0.02)
    assert predicate(), "等待异步业务结果超时"


def _node(node_id: str, config: dict[str, Any], *, name: str = "", x: int = 0, y: int = 0) -> dict[str, Any]:
    return {"node_id": node_id, "name": name, "x": x, "y": y, "enabled": True, "config": config}


def _edge(edge_id: str, src: str, src_port: str, dst: str, dst_port: str, kind: str = "data") -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "source_node_id": src,
        "source_port_id": src_port,
        "target_node_id": dst,
        "target_port_id": dst_port,
        "kind": kind,
    }


def test_retention_settings_default_validation_and_persistence_across_reopen(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 20
    assert "wb_settings" in expected_tables()

    scene = Scene(tmp_path / "retention_settings")
    with scene.open() as s:
        initial = s.call("GET", "settings/retention")
        assert initial == {"detail_retention_days": 30}

        bad_zero = s.http.put("settings/retention", json={"detail_retention_days": 0})
        assert bad_zero.status_code == 422

        bad_neg = s.http.put("settings/retention", json={"detail_retention_days": -5})
        assert bad_neg.status_code == 422

        bad_bool = s.http.put("settings/retention", json={"detail_retention_days": True})
        assert bad_bool.status_code == 422

        updated = s.call("PUT", "settings/retention", {"detail_retention_days": 14})
        assert updated == {"detail_retention_days": 14}

    with scene.open() as s2:
        assert s2.call("GET", "settings/retention") == {"detail_retention_days": 14}
        permanent = s2.call("PUT", "settings/retention", {"detail_retention_days": None})
        assert permanent == {"detail_retention_days": None}

    with scene.open() as s3:
        assert s3.call("GET", "settings/retention") == {"detail_retention_days": None}


def test_trace_run_stock_search_by_code_and_name_frozen_after_edits_and_reopen(tmp_path: Path, monkeypatch) -> None:
    scene = Scene(tmp_path / "trace_frozen")

    def read_source(strategy_id: str, trading_date: date, deadline: datetime, observed=()) -> SourceObservation:
        return SourceObservation(
            "complete",
            (
                Security("SZ", "000001", "平安银行"),
                Security("SZ", "000002", "万科A"),
            ),
            received_at=scene.clock.now(),
        )

    monkeypatch.setattr(scene, "source", read_source)

    with scene.open() as s:
        sim_unit = _sim_unit(s, "模拟单元甲", "100000")
        sim_uid = sim_unit["unit_id"]

        s.call(
            "PUT",
            "formulas/trace_metric",
            {
                "formula_id": "trace_metric",
                "name": "原始指标V1",
                "text": "价:DYNAINFO(7);",
                "parameters": [],
                "outputs": [{"name": "价", "kind": "number"}],
            },
        )
        formula_use = {
            "formula_id": "trace_metric",
            "outputs": ["价"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
        }

        wf = s.call("POST", "workflows", {"name": "追溯测试流"})
        wid = wf["workflow_id"]
        rev0 = wf["revision_id"]
        graph_v1 = {
            "nodes": [
                _node(
                    "entry",
                    {"kind": "trigger", "name": "手动入口V1", "schedule": {"mode": "manual"}},
                    name="手动入口V1",
                ),
                _node(
                    "src", {"kind": "source", "plugin_id": "niulai", "strategy_id": "morning_star"}, name="早盘来源V1"
                ),
                _node(
                    "calc",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "均价统计",
                                "value": {
                                    "kind": "set_stat",
                                    "stat": "avg",
                                    "target": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                                "unit": "yuan",
                            },
                            {
                                "kind": "formula_outputs",
                                "use": formula_use,
                            },
                        ],
                    },
                    name="指标计算V1",
                ),
                _node(
                    "sort",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                                "direction": "ascending",
                            }
                        ],
                    },
                    name="价格排序V1",
                ),
                _node(
                    "route",
                    {
                        "kind": "route",
                        "match_mode": "independent",
                        "show_other": True,
                        "rules": [
                            {
                                "port_id": "branch_a",
                                "name": "分支甲V1",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "formula",
                                            "use": formula_use,
                                            "comparisons": {
                                                "价": {
                                                    "operator": "le",
                                                    "threshold": {"kind": "constant", "value": 10.5},
                                                }
                                            },
                                            "combine": "all",
                                        }
                                    ],
                                },
                            },
                            {
                                "port_id": "branch_b",
                                "name": "分支乙V1",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 9.0},
                                            },
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                    name="双路分流V1",
                ),
                _node(
                    "buy_a",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            "pricing": {"mode": "fixed", "price": "10.0"},
                            "confirmation": "auto",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="分支甲买入V1",
                ),
            ],
            "edges": [
                _edge("e1", "entry", "start", "src", "start", "start"),
                _edge("e2", "src", "out", "calc", "in"),
                _edge("e3", "calc", "out", "sort", "in"),
                _edge("e4", "sort", "out", "route", "in"),
                _edge("e5", "route", "branch_a", "buy_a", "in"),
            ],
        }
        saved1 = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev0, "graph": graph_v1})
        rev1 = saved1["revision_id"]
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call(
            "PUT",
            f"workflows/{wid}/entries/entry/authorization",
            {"environment": "simulated", "authorized": True},
        )
        run1_id = s.run(wid, rev1, advance_clock=False)
        # Wait deterministically for auto-submitted simulated order
        _wait_for(
            s,
            lambda: len(s.call("GET", f"runs/{run1_id}/trace?query=000001")["matches"][0]["units"][0]["orders"]) == 1,
        )

        # Rename nodes and edit formula to V2 in a new revision
        s.call(
            "PUT",
            "formulas/trace_metric",
            {
                "formula_id": "trace_metric",
                "name": "修改后指标V2",
                "text": "价:DYNAINFO(7)*2;",
                "parameters": [],
                "outputs": [{"name": "价", "kind": "number"}],
            },
        )
        graph_v2 = {
            **graph_v1,
            "nodes": [{**n, "name": f"{n['name']}_改名后"} for n in graph_v1["nodes"]],
        }
        s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev1, "graph": graph_v2})

    # Reopen workbench and verify trace still renders frozen V1 revision & formula snapshot
    with scene.open() as s2:
        by_name = s2.call("GET", f"runs/{run1_id}/trace?query=平安")
        by_code = s2.call("GET", f"runs/{run1_id}/trace?query=000001")
        assert by_name["detail_state"] == "available"
        assert by_code["detail_state"] == "available"
        assert by_name["revision_id"] == rev1
        assert by_name["details_pruned"] is False

        # Frozen node names & set_stat denominators preserved
        node_counts = {n["node_id"]: n for n in by_name["node_counts"]}
        assert node_counts["route"]["node_name"] == "双路分流V1"
        assert node_counts["calc"]["node_name"] == "指标计算V1"
        assert any(stat["valid_count"] == 2 for stat in node_counts["calc"]["set_stats"])

        # Frozen formula snapshot preserved with V1 text
        assert len(by_name["formula_snapshots"]) >= 1
        assert by_name["formula_snapshots"][0]["definition"]["text"] == "价:DYNAINFO(7);"

        # Matched stock traversed both branch_a and branch_b and has simulated unit plan/order
        assert len(by_name["matches"]) == 1
        match = by_name["matches"][0]
        assert match["security"]["code"] == "000001"
        assert match["security"]["name"] == "平安银行"
        assert "buy_a" in match["visited_node_ids"]
        route_ports = {h["port_id"] for h in match["hops"] if h["node_id"] == "route"}
        assert route_ports == {"branch_a", "branch_b"}
        assert any(h["rank"] == 1 for h in match["hops"] if h["node_id"] == "sort")
        assert any(h["node_name"] == "双路分流V1" for h in match["hops"] if h["node_id"] == "route")

        assert len(match["units"]) == 1
        unit_trace = match["units"][0]
        assert unit_trace["unit_id"] == sim_uid
        assert len(unit_trace["plans"]) == 1
        assert len(unit_trace["orders"]) == 1
        assert match["protected"] is True

        # Non-matching stock in unpruned run returns detail_state="empty"
        missing = s2.call("GET", f"runs/{run1_id}/trace?query=600999")
        assert missing["detail_state"] == "empty"
        assert missing["matches"] == []
        assert len(missing["node_counts"]) == len(by_name["node_counts"])

        # Corrupt / delete an expected formula snapshot -> explicit read_failed (503)
        with sqlite3.connect(scene.path / DATABASE_NAME) as conn:
            conn.execute("DELETE FROM formula_snapshot WHERE run_id=?", (run1_id,))
            conn.commit()
        corrupt_resp = s2.http.get(f"runs/{run1_id}/trace", params={"query": "000001"})
        assert corrupt_resp.status_code == 503
        assert corrupt_resp.json()["code"] == "read_failed"


def test_retention_pruning_protects_trade_evidence_unfilled_orders_and_distinguishes_pruned_vs_empty(
    tmp_path: Path, monkeypatch
) -> None:
    scene = Scene(tmp_path / "retention_prune")
    source_mode = {"empty": False}

    def read_source(strategy_id: str, trading_date: date, deadline: datetime, observed=()) -> SourceObservation:
        if source_mode["empty"]:
            return SourceObservation("complete", (), received_at=scene.clock.now())
        return SourceObservation(
            "complete",
            (
                Security("SZ", "000001", "平安银行"),
                Security("SZ", "000002", "万科A"),
            ),
            received_at=scene.clock.now(),
        )

    monkeypatch.setattr(scene, "source", read_source)

    with scene.open() as s:
        sim_uid = _sim_unit(s, "模拟保留单元", "100000")["unit_id"]
        s.call("PUT", "settings/retention", {"detail_retention_days": 7})

        wf = s.call("POST", "workflows", {"name": "保留与清理流"})
        wid = wf["workflow_id"]
        rev0 = wf["revision_id"]
        graph = {
            "nodes": [
                _node(
                    "entry", {"kind": "trigger", "name": "手动入口", "schedule": {"mode": "manual"}}, name="手动入口"
                ),
                _node("src", {"kind": "source", "plugin_id": "niulai", "strategy_id": "morning_star"}, name="选股来源"),
                _node(
                    "calc",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "平均最新价",
                                "value": {
                                    "kind": "set_stat",
                                    "stat": "avg",
                                    "target": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                                "unit": "yuan",
                            }
                        ],
                    },
                    name="集合统计",
                ),
                _node(
                    "sort",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                                "direction": "ascending",
                            }
                        ],
                    },
                    name="按价排序",
                ),
                _node(
                    "route",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "rules": [
                            {
                                "port_id": "low_price",
                                "name": "低价股",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "le",
                                                "threshold": {"kind": "constant", "value": 10.5},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                    name="筛选低价",
                ),
                _node(
                    "buy",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [sim_uid],
                        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100}},
                        "rule": {
                            "priority": 10,
                            # Limit price 9.10 stays resting/unfilled since offline market has empty book/last=10
                            "pricing": {"mode": "fixed", "price": "9.10"},
                            "confirmation": "auto",
                            "shortage_policy": "best_effort",
                        },
                    },
                    name="限价买入",
                ),
            ],
            "edges": [
                _edge("e1", "entry", "start", "src", "start", "start"),
                _edge("e2", "src", "out", "calc", "in"),
                _edge("e3", "calc", "out", "sort", "in"),
                _edge("e4", "sort", "out", "route", "in"),
                _edge("e5", "route", "low_price", "buy", "in"),
            ],
        }
        rev = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev0, "graph": graph})[
            "revision_id"
        ]
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call(
            "PUT",
            f"workflows/{wid}/entries/entry/authorization",
            {"environment": "simulated", "authorized": True},
        )
        run_trade_id = s.run(wid, rev, advance_clock=False)
        # Wait deterministically for auto-submitted resting unfilled order
        _wait_for(
            s,
            lambda: (
                len(s.call("GET", f"runs/{run_trade_id}/trace?query=000001")["matches"][0]["units"][0]["orders"]) == 1
            ),
        )

        # Confirm 000001 has a submitted-but-unfilled order and 000002 has no trade
        t1 = s.call("GET", f"runs/{run_trade_id}/trace?query=000001")
        assert t1["detail_state"] == "available"
        assert len(t1["matches"][0]["units"][0]["orders"]) == 1
        assert t1["matches"][0]["units"][0]["orders"][0]["filled_shares"] == 0
        t2 = s.call("GET", f"runs/{run_trade_id}/trace?query=000002")
        assert t2["detail_state"] == "available"
        assert t2["matches"][0]["protected"] is False

        # Second run on next trading day (Monday 2026-11-23) with genuinely empty source output
        scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
        source_mode["empty"] = True
        run_empty_id = s.run(wid, rev, advance_clock=False)

    # Reopen after 2 days (Wed 2026-11-25, < 7 days retention): nothing pruned yet
    scene.clock.at = datetime(2026, 11, 25, 10, 0, tzinfo=BEIJING)
    with scene.open() as s_early:
        assert s_early.call("GET", f"runs/{run_trade_id}/trace?query=000002")["detail_state"] == "available"

    # Reopen after > 7 days (Mon 2026-12-07): automatic pruning runs on startup
    scene.clock.at = datetime(2026, 12, 7, 10, 0, tzinfo=BEIJING)
    with scene.open() as s_pruned:
        run_summary = s_pruned.call("GET", f"runs/{run_trade_id}")
        assert run_summary["details_pruned"] is True
        assert run_summary["details_pruned_at"] is not None

        # Non-protected stock 000002 is pruned, while node counts, exit stats & set_stats denominators remain intact!
        pruned_trace = s_pruned.call("GET", f"runs/{run_trade_id}/trace?query=000002")
        assert pruned_trace["detail_state"] == "pruned"
        assert pruned_trace["details_pruned"] is True
        assert pruned_trace["matches"] == []
        counts_by_node = {n["node_id"]: n for n in pruned_trace["node_counts"]}
        assert counts_by_node["src"]["total"] == 2
        assert any(stat["valid_count"] == 2 for stat in counts_by_node["calc"]["set_stats"])
        route_ports = {p["port_id"]: p for p in counts_by_node["route"]["ports"]}
        assert route_ports["low_price"]["total"] == 1
        assert route_ports["other"]["total"] == 1
        assert route_ports["low_price"]["input_total"] == 2

        # Protected stock 000001 (submitted-but-unfilled order!) retains full path, rank, plan & order!
        protected_trace = s_pruned.call("GET", f"runs/{run_trade_id}/trace?query=000001")
        assert protected_trace["detail_state"] == "available"
        assert len(protected_trace["matches"]) == 1
        match = protected_trace["matches"][0]
        assert match["protected"] is True
        assert match["has_member_details"] is True
        assert any(h["rank"] == 1 for h in match["hops"] if h["node_id"] == "sort")
        assert len(match["units"][0]["plans"]) == 1
        assert len(match["units"][0]["orders"]) == 1

        # Genuinely empty run remains detail_state="empty", NOT "pruned"!
        empty_run = s_pruned.call("GET", f"runs/{run_empty_id}")
        assert empty_run["details_pruned"] is False
        empty_trace = s_pruned.call("GET", f"runs/{run_empty_id}/trace?query=000002")
        assert empty_trace["detail_state"] == "empty"

        # Now set retention to permanent (None) and create a non-protected run; advance 45 days -> NOT pruned!
        s_pruned.call("PUT", "settings/retention", {"detail_retention_days": None})
        source_mode["empty"] = False
        s_pruned.call(
            "PUT",
            f"workflows/{wid}/entries/entry/authorization",
            {"environment": "simulated", "authorized": False},
        )
        run_perm_id = s_pruned.run(wid, rev, advance_clock=False)

    scene.clock.at = scene.clock.at + timedelta(days=45)
    with scene.open() as s_perm:
        perm_trace = s_perm.call("GET", f"runs/{run_perm_id}/trace?query=000002")
        assert perm_trace["detail_state"] == "available"
        assert perm_trace["details_pruned"] is False


def test_v20_init_reopen_backup_isolated_restore_and_legacy_db_byte_preservation(tmp_path: Path) -> None:
    import hashlib

    import pytest

    from storage.database import CONFIG_NAME, FormatError, WorkbenchDatabase

    data_dir = tmp_path / "v20_live"
    restore_dir = tmp_path / "v20_restored"
    scene = Scene(data_dir)
    with scene.open() as s:
        s.call("PUT", "settings/retention", {"detail_retention_days": 15})
        wf = s.call("POST", "workflows", {"name": "备份恢复验证流"})
        backup = s.call("POST", "backups")
        verified = s.call("POST", f"backups/{backup['backup_id']}/verify")
        assert verified["backup_id"] == backup["backup_id"]
        restored = s.call("POST", f"backups/{backup['backup_id']}/restore", {"directory": str(restore_dir)})
        assert Path(restored["directory"]).resolve() == restore_dir.resolve()

    # Open restored directory in isolation and verify retention setting & workflow persisted
    with scene.open(path=restore_dir) as s_restored:
        assert s_restored.call("GET", "settings/retention") == {"detail_retention_days": 15}
        workflows = s_restored.call("GET", "workflows")["items"]
        assert any(item["workflow_id"] == wf["workflow_id"] for item in workflows)

    # Legacy v19 database raises explicit FormatError and keeps original files byte-for-byte untouched
    legacy_dir = tmp_path / "legacy_v19"
    WorkbenchDatabase.initialize(legacy_dir)
    with sqlite3.connect(legacy_dir / DATABASE_NAME) as conn:
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION - 1}")
        conn.commit()

    def _hashes(directory: Path) -> dict[str, str]:
        return {
            p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*"))
            if p.is_file()
        }

    before_legacy = _hashes(legacy_dir)
    with pytest.raises(FormatError):
        WorkbenchDatabase.open(legacy_dir)
    assert _hashes(legacy_dir) == before_legacy

    # Corrupt/unreadable DB bytes raise explicit FormatError and remain byte-for-byte untouched
    corrupt_dir = tmp_path / "corrupt_db"
    corrupt_dir.mkdir()
    (corrupt_dir / CONFIG_NAME).write_text((legacy_dir / CONFIG_NAME).read_text(encoding="utf-8"), encoding="utf-8")
    (corrupt_dir / DATABASE_NAME).write_bytes(b"NOT A VALID SQLITE DATABASE HEADER" * 16)
    before_corrupt = _hashes(corrupt_dir)
    with pytest.raises(FormatError):
        WorkbenchDatabase.open(corrupt_dir)
    assert _hashes(corrupt_dir) == before_corrupt
