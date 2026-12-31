from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any

from tradedag_sdk.sources import SourceObservation

from tests.support.scenes import Scene, source
from tests.support.terminal_fake import position_fact
from tests.unit._helpers import _seed_sim_holding, _sim_unit
from tradedag.kernel.types import BEIJING, Security


def _node(node_id: str, config: dict[str, Any], *, x: int = 0, y: int = 0, enabled: bool = True) -> dict[str, Any]:
    return {"node_id": node_id, "x": x, "y": y, "enabled": enabled, "config": config}


def _edge(
    edge_id: str,
    src: str,
    src_port: str,
    dst: str,
    dst_port: str,
    kind: str = "data",
) -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "source_node_id": src,
        "source_port_id": src_port,
        "target_node_id": dst,
        "target_port_id": dst_port,
        "kind": kind,
    }


def _price_formula(scene: Scene, formula_id: str = "last_price") -> dict[str, Any]:
    scene.call(
        "PUT",
        f"formulas/{formula_id}",
        {
            "formula_id": formula_id,
            "name": "最新价",
            "text": "价:DYNAINFO(7);",
            "parameters": [],
            "outputs": [{"name": "价", "kind": "number"}],
        },
    )
    return {
        "formula_id": formula_id,
        "outputs": ["价"],
        "parameters": {},
        "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
    }


def test_merge_three_sources_exclude_holdings_and_reuse_snapshot_across_reopen(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "workbench"
    scene = Scene(data_dir)
    scene.window.holdings = (position_fact("000002", "SZ", "300", "200"),)
    calls: dict[str, int] = {"auction_long": 0, "morning_star": 0, "auction_alpha": 0}
    catalog_members = {
        "auction_long": (
            Security("SZ", "000001", "平安银行"),
            Security("SZ", "000002", "万科A"),
            Security("SH", "600000", "浦发银行"),
        ),
        "morning_star": (
            Security("SZ", "000001", "平安银行"),
            Security("SZ", "000002", "万科A"),
            Security("SH", "600001", "邯郸钢铁"),
        ),
        "auction_alpha": (
            Security("SZ", "000002", "万科A"),
            Security("SH", "600000", "浦发银行"),
            Security("SH", "600002", "齐鲁石化"),
        ),
    }

    def read_source(strategy_id: str, trading_date: date, deadline: datetime, observed=()) -> SourceObservation:
        calls[strategy_id] += 1
        now = scene.clock.now()
        return SourceObservation("complete", catalog_members[strategy_id], received_at=now, available_at=now)

    monkeypatch.setattr(scene, "source", read_source)

    with scene.open() as s:
        unit_live = s.setup_unit(
            "实盘甲",
            20000,
            [
                {
                    "security": {"market": "SZ", "code": "000002"},
                    "shares": 200,
                    "amount": 1800,
                    "fee": 0,
                    "bought": "2026-11-18",
                },
                {
                    "security": {"market": "SZ", "code": "000002"},
                    "shares": 100,
                    "amount": 900,
                    "fee": 0,
                    "bought": "2026-11-20",
                },
            ],
        )
        unit_sim = _sim_unit(s, "模拟乙", "20000")
        _seed_sim_holding(s, unit_sim, "000002", 400, Decimal("9.50"), date(2026, 11, 18))

        node_types = {item["kind"]: item for item in s.call("GET", "field-catalog")["node_types"]}
        assert "strategy_hits" not in node_types
        assert "securities" in node_types
        assert [p["port_id"] for p in node_types["securities"]["ports"]] == ["start", "out"]
        assert node_types["source"]["ports"][1]["data_types"] == ["stocks"]
        assert node_types["positions"]["ports"][1]["data_types"] == ["stocks"]

        price_use = _price_formula(s)
        wf = s.call("POST", "workflows", {"name": "三来源投票排除持仓"})
        wid, rev = wf["workflow_id"], wf["revision_id"]

        graph = {
            "nodes": [
                _node("entry", {"kind": "trigger", "name": "早盘选股", "schedule": {"mode": "manual"}}),
                _node("src_a1", source("auction_long")),
                _node("src_a2", source("auction_long")),
                _node("src_b", source("morning_star")),
                _node("src_c", source("auction_alpha")),
                _node("pos", {"kind": "positions", "unit_ids": [unit_live, unit_sim["unit_id"]]}),
                _node("union", {"kind": "set", "operation": "union"}),
                _node("inter", {"kind": "set", "operation": "intersection"}),
                _node("diff", {"kind": "set", "operation": "difference"}),
                _node(
                    "vote",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": False,
                        "rules": [
                            {
                                "port_id": "two_plus",
                                "name": "至少两家命中",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "source",
                                                "field": "strategy_hit_count",
                                            },
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 2},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                ),
                _node(
                    "sort",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": price_use, "output": "价"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
                _node(
                    "idle_sec",
                    {"kind": "securities", "securities": [{"market": "SH", "code": "600519", "name": "贵州茅台"}]},
                ),
                _node(
                    "idle_sort",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": price_use, "output": "价"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
            ],
            "edges": [
                _edge("s1", "entry", "start", "src_a1", "start", "start"),
                _edge("s2", "entry", "start", "src_a2", "start", "start"),
                _edge("s3", "entry", "start", "src_b", "start", "start"),
                _edge("s4", "entry", "start", "src_c", "start", "start"),
                _edge("s5", "entry", "start", "pos", "start", "start"),
                _edge("u1", "src_a1", "out", "union", "in"),
                _edge("u2", "src_a2", "out", "union", "in"),
                _edge("u3", "src_b", "out", "union", "in"),
                _edge("u4", "src_c", "out", "union", "in"),
                _edge("i1", "union", "out", "inter", "in"),
                _edge("i2", "pos", "out", "inter", "in"),
                _edge("dm", "union", "out", "diff", "minuend"),
                _edge("ds", "pos", "out", "diff", "subtrahend"),
                _edge("dv", "diff", "out", "vote", "in"),
                _edge("vs", "vote", "two_plus", "sort", "in"),
                _edge("idle_e", "idle_sec", "out", "idle_sort", "in"),
            ],
        }
        saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": graph})
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")

        first_observed = s.clock.now()
        run1_id = s.run(wid, rev, advance_clock=False)
        res1 = {item["node_id"]: item for item in s.call("GET", f"runs/{run1_id}/results")["items"]}

        assert "idle_sec" not in res1 and "idle_sort" not in res1
        union_members = {
            m["subject"]["code"]: m for m in s.call("GET", f"runs/{run1_id}/nodes/union/ports/out/members")["items"]
        }
        assert {code: m["strategy_hit_count"] for code, m in union_members.items()} == {
            "000001": 2,
            "000002": 3,
            "600000": 2,
            "600001": 1,
            "600002": 1,
        }

        (inter_m,) = s.call("GET", f"runs/{run1_id}/nodes/inter/ports/out/members")["items"]
        assert inter_m["subject"]["code"] == "000002"
        assert inter_m["strategy_hit_count"] == 3
        assert sorted(inter_m["source_ids"]) == [
            "niulai/auction_alpha",
            "niulai/auction_long",
            "niulai/morning_star",
        ]
        holdings_by_unit = {h["unit_id"]: h for h in inter_m["holdings"]}
        assert set(holdings_by_unit) == {unit_live, unit_sim["unit_id"]}
        assert holdings_by_unit[unit_live]["shares"] == 300
        assert holdings_by_unit[unit_live]["sellable_shares"] == 200
        assert Decimal(holdings_by_unit[unit_live]["cost_price"]) == Decimal(9)
        assert holdings_by_unit[unit_sim["unit_id"]]["shares"] == 400
        assert holdings_by_unit[unit_sim["unit_id"]]["sellable_shares"] == 400

        diff_codes = [
            m["subject"]["code"] for m in s.call("GET", f"runs/{run1_id}/nodes/diff/ports/out/members")["items"]
        ]
        assert diff_codes == ["600000", "600001", "600002", "000001"]

        two_plus = s.call("GET", f"runs/{run1_id}/nodes/vote/ports/two_plus/members")["items"]
        other_exit = s.call("GET", f"runs/{run1_id}/nodes/vote/ports/other/members")["items"]
        assert [(m["subject"]["code"], m["strategy_hit_count"]) for m in two_plus] == [("600000", 2), ("000001", 2)]
        assert [(m["subject"]["code"], m["strategy_hit_count"]) for m in other_exit] == [
            ("600001", 1),
            ("600002", 1),
        ]
        sorted_members = s.call("GET", f"runs/{run1_id}/nodes/sort/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"]) for m in sorted_members] == [("000001", 1), ("600000", 2)]

        trace = s.call("GET", f"runs/{run1_id}/member-trace?market=SZ&code=000002")
        inter_hop = next(h for h in trace["hops"] if h["node_id"] == "inter")
        assert inter_hop["strategy_hit_count"] == 3
        assert len(inter_hop["holdings"]) == 2
        assert len(inter_hop["source_ids"]) == 3

        assert calls == {"auction_long": 1, "morning_star": 1, "auction_alpha": 1}

    scene.clock.at = first_observed + timedelta(minutes=15)

    def fail_if_refetched(strategy_id: str, trading_date: date, deadline: datetime, observed=()) -> SourceObservation:
        raise AssertionError(f"完整快照重开后不应重新读取来源 {strategy_id}")

    monkeypatch.setattr(scene, "source", fail_if_refetched)
    with scene.open() as s2:
        reopened_rev = s2.call("GET", f"workflows/{wid}/revisions/{rev}")
        assert any(n["node_id"] == "idle_sec" for n in reopened_rev["graph"]["nodes"])
        run2_id = s2.run(wid, rev, advance_clock=False)
        res2 = {item["node_id"]: item for item in s2.call("GET", f"runs/{run2_id}/results")["items"]}
        src_a_stamps = res2["src_a1"]["inputs"]
        assert len(src_a_stamps) == 1
        assert datetime.fromisoformat(src_a_stamps[0]["received_at"]) == first_observed
        two_plus_2 = s2.call("GET", f"runs/{run2_id}/nodes/vote/ports/two_plus/members")["items"]
        assert [(m["subject"]["code"], m["strategy_hit_count"]) for m in two_plus_2] == [("600000", 2), ("000001", 2)]


def test_securities_multi_branch_holdings_dedup_and_upstream_public_failure_isolation(
    tmp_path: Path, monkeypatch
) -> None:
    scene = Scene(tmp_path / "isolation")
    scene.window.holdings = (position_fact("000001", "SZ", "300", "300"),)

    def read_source(strategy_id: str, trading_date: date, deadline: datetime, observed=()) -> SourceObservation:
        if strategy_id == "auction_long":
            raise RuntimeError("上游选股接口异常")
        now = scene.clock.now()
        return SourceObservation("complete", (), received_at=now, available_at=now)

    monkeypatch.setattr(scene, "source", read_source)

    with scene.open() as s:
        unit_live = s.setup_unit(
            "实盘一",
            10000,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 300,
                    "amount": 2400,
                    "fee": 0,
                    "bought": "2026-11-18",
                }
            ],
        )
        unit_sim = _sim_unit(s, "模拟一", "20000")
        _seed_sim_holding(s, unit_sim, "000001", 500, Decimal("9.00"), date(2026, 11, 18))

        price_use = _price_formula(s)
        wf = s.call("POST", "workflows", {"name": "故障隔离与手动指定股票"})
        wid, rev = wf["workflow_id"], wf["revision_id"]

        bad_sell = {
            "nodes": [
                _node("entry", {"kind": "trigger", "name": "入口", "schedule": {"mode": "manual"}}),
                _node("sec", {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]}),
                _node(
                    "sell",
                    {
                        "kind": "trade",
                        "action": "sell",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "sizing": {"mode": "all", "value": None},
                        "rule": {
                            "priority": 1,
                            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                            "confirmation": "manual",
                            "opening_auction": False,
                            "closing_auction": False,
                            "pre_submit": False,
                        },
                    },
                ),
            ],
            "edges": [
                _edge("s0", "entry", "start", "sec", "start", "start"),
                _edge("d0", "sec", "out", "sell", "in"),
            ],
        }
        resp = s.http.post(f"workflows/{wid}/inspect", json=bad_sell)
        assert resp.status_code == 200
        body = resp.json()
        assert body["valid"] is False and any(issue["node_id"] == "sell" for issue in body["issues"])

        graph = {
            "nodes": [
                _node("entry", {"kind": "trigger", "name": "混合入口", "schedule": {"mode": "manual"}}),
                _node("src_broken", source("auction_long")),
                _node("src_empty", source("morning_star")),
                _node("dep_union", {"kind": "set", "operation": "union"}),
                _node("pos_all", {"kind": "positions", "unit_ids": [unit_live, unit_sim["unit_id"]]}),
                _node("pos_live", {"kind": "positions", "unit_ids": [unit_live]}),
                _node(
                    "manual",
                    {
                        "kind": "securities",
                        "securities": [
                            {"market": "SZ", "code": "000001", "name": "平安银行"},
                            {"market": "SH", "code": "600000", "name": "浦发银行"},
                        ],
                    },
                ),
                _node("ok_union", {"kind": "set", "operation": "union"}),
                _node(
                    "ok_sort",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "formula", "use": price_use, "output": "价"},
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
            ],
            "edges": [
                _edge("s1", "entry", "start", "src_broken", "start", "start"),
                _edge("s2", "entry", "start", "src_empty", "start", "start"),
                _edge("s3", "entry", "start", "pos_all", "start", "start"),
                _edge("s4", "entry", "start", "pos_live", "start", "start"),
                _edge("s5", "entry", "start", "manual", "start", "start"),
                _edge("b1", "src_broken", "out", "dep_union", "in"),
                _edge("b2", "src_empty", "out", "dep_union", "in"),
                _edge("o1", "pos_all", "out", "ok_union", "in"),
                _edge("o2", "pos_live", "out", "ok_union", "in"),
                _edge("o3", "manual", "out", "ok_union", "in"),
                _edge("os", "ok_union", "out", "ok_sort", "in"),
            ],
        }
        saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": graph})
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")

        run = s.call("POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})
        s.wait_run(run["run_id"], expected_status="partial")
        res = {item["node_id"]: item for item in s.call("GET", f"runs/{run['run_id']}/results")["items"]}

        assert res["src_broken"]["status"] == "read_failed"
        assert res["dep_union"]["status"] == "blocked"
        assert res["src_empty"]["status"] == "succeeded" and res["src_empty"]["total"] == 0
        assert res["ok_sort"]["status"] == "succeeded"
        sorted_items = s.call("GET", f"runs/{run['run_id']}/nodes/ok_sort/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"]) for m in sorted_items] == [("000001", 1), ("600000", 2)]
        h_000001 = {h["unit_id"]: h for h in sorted_items[0]["holdings"]}
        assert len(sorted_items[0]["holdings"]) == 2
        assert set(h_000001) == {unit_live, unit_sim["unit_id"]}
        assert sorted_items[0]["shares"] == 800
        assert sorted_items[1]["holdings"] == []


def test_batched_source_timeout_and_independent_consumer_continuation(tmp_path: Path, monkeypatch) -> None:
    scene = Scene(tmp_path / "batch_timeout")
    start_time = datetime(2026, 11, 20, 9, 30, 0, tzinfo=BEIJING)
    scene.clock.at = start_time
    poll_count = 0
    seen_observed: list[tuple] = []
    poll_events = {i: Event() for i in (1, 2, 3, 4)}

    def read_batched(strategy_id: str, trading_date: date, deadline: datetime, observed=()) -> SourceObservation:
        nonlocal poll_count
        poll_count += 1
        seen_observed.append(observed)
        current = poll_count
        now = scene.clock.now()
        try:
            if current == 1:
                return SourceObservation(
                    "pending",
                    members=(Security("SZ", "000001", "旧名"),),
                    received_at=now,
                    next_check_at=now + timedelta(seconds=10),
                    cutoff=start_time + timedelta(minutes=2),
                )
            if current == 2:
                return SourceObservation(
                    "pending",
                    members=(Security("SZ", "000001", "平安银行"),),
                    received_at=now,
                    next_check_at=now + timedelta(seconds=10),
                    cutoff=start_time + timedelta(minutes=2),
                )
            if current == 3:
                return SourceObservation(
                    "pending",
                    members=(),
                    received_at=now,
                    next_check_at=now + timedelta(seconds=10),
                    cutoff=start_time + timedelta(minutes=2),
                )
            return SourceObservation(
                "complete",
                members=(Security("SH", "600000", "浦发银行"),),
                received_at=now,
                available_at=now,
                cutoff=start_time + timedelta(minutes=2),
            )
        finally:
            if current in poll_events:
                poll_events[current].set()

    monkeypatch.setattr(scene, "source", read_batched)

    with scene.open() as s:
        wf = s.call("POST", "workflows", {"name": "独立消费者分批复用"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        graph = {
            "nodes": [
                _node(
                    "short_entry",
                    {
                        "kind": "trigger",
                        "name": "短超时入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 15,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node(
                    "long_entry",
                    {
                        "kind": "trigger",
                        "name": "长等待入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 120,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node("src", source("auction_long")),
            ],
            "edges": [
                _edge("s1", "short_entry", "start", "src", "start", "start"),
                _edge("s2", "long_entry", "start", "src", "start", "start"),
            ],
        }
        saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": graph})
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/short_entry/resume")
        s.call("POST", f"workflows/{wid}/entries/long_entry/resume")

        short_run = s.call("POST", f"workflows/{wid}/entries/short_entry/runs", {"revision_id": rev})
        long_run = s.call("POST", f"workflows/{wid}/entries/long_entry/runs", {"revision_id": rev})

        assert poll_events[1].wait(5)
        s.clock.at = start_time + timedelta(seconds=10)
        s.scheduler_wake.set()
        assert poll_events[2].wait(5)

        s.clock.at = start_time + timedelta(seconds=20)
        s.scheduler_wake.set()
        s.wait_run(short_run["run_id"], expected_status="timed_out", advance_clock=False)
        assert poll_events[3].wait(5)

        s.clock.at = start_time + timedelta(seconds=30)
        s.scheduler_wake.set()
        assert poll_events[4].wait(5)
        s.wait_run(long_run["run_id"], expected_status="succeeded", advance_clock=False)
        members = s.call("GET", f"runs/{long_run['run_id']}/nodes/src/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["subject"]["name"]) for m in members] == [
            ("600000", "浦发银行"),
            ("000001", "平安银行"),
        ]
        assert seen_observed[-1][0].security.code == "000001"
        assert seen_observed[-1][0].first_seen_at == start_time
