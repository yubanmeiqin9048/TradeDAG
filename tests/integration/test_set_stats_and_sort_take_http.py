from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from tradedag_sdk import BEIJING, Problem, Quote, Security, Stamp
from tradedag_sdk.market import StopSignal

from tests.support.scenes import Scene


def _node(node_id: str, config: dict[str, Any], name: str = "") -> dict[str, Any]:
    return {"node_id": node_id, "name": name, "x": 0, "y": 0, "enabled": True, "config": config}


def _edge(
    src: str, dst: str, kind: str = "data", src_port: str | None = None, dst_port: str | None = None
) -> dict[str, Any]:
    sp = src_port if src_port is not None else ("start" if kind == "start" else "out")
    dp = dst_port if dst_port is not None else ("start" if kind == "start" else "in")
    return {
        "edge_id": f"e-{src}-{sp}-{dst}-{dp}",
        "source_node_id": src,
        "source_port_id": sp,
        "target_node_id": dst,
        "target_port_id": dp,
        "kind": kind,
    }


def _make_quote(sec: Security, now: datetime, last: float, prev: float = 10.0, amount: float | None = None) -> Quote:
    stamp = Stamp("q-1", now, None, now.astimezone(BEIJING).date(), "offline_market")
    pct = (Decimal(str(last)) / Decimal(str(prev)) - 1) * 100
    amt = Decimal(str(amount if amount is not None else last * 10000))
    return Quote(
        security=sec,
        stamp=stamp,
        last=Decimal(str(last)),
        open=Decimal(str(prev)),
        previous_close=Decimal(str(prev)),
        change_pct=pct,
        upper_limit=Decimal(str(round(prev * 1.1, 2))),
        lower_limit=Decimal(str(round(prev * 0.9, 2))),
        bids=(),
        asks=(),
        book_stamp=stamp,
        high=Decimal(str(max(last, prev))),
        low=Decimal(str(min(last, prev))),
        volume_shares=Decimal(10000),
        amount=amt,
        problems=(),
    )


def _wait_run_done(s: Scene, run_id: str, expected_status: str = "succeeded") -> dict[str, Any]:
    s.wait_run(run_id, expected_status=expected_status)
    return s.call("GET", f"runs/{run_id}")


def test_http_set_stats_denominator_75_vs_60_fixed_weights_and_empty_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "stats")

    def custom_quote_many(
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...] = (),
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        now = scene.clock.now()
        table = {
            "000001": (10.30, 10.0, 60_0000),
            "000002": (10.20, 10.0, 30_0000),
            "000003": (10.10, 10.0, 10_0000),
            "000004": (9.90, 10.0, 5_0000),
        }
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            if sec.code in table:
                last, prev, amt = table[sec.code]
                out[sec] = _make_quote(sec, now, last, prev, amount=amt)
            else:
                out[sec] = Problem("missing_input", f"{sec.code} 缺失行情", subject=sec)
        return out

    monkeypatch.setattr(scene.market_capability, "quote_many", custom_quote_many)

    with scene.open() as s:
        wf = s.call("POST", "workflows", {"name": "集合统计与分母验收"})
        wid = wf["workflow_id"]
        rev_id = wf["revision_id"]

        up_cond = {
            "kind": "group",
            "combine": "all",
            "items": [
                {
                    "kind": "compare",
                    "left": {"kind": "field", "namespace": "market", "field": "change_pct"},
                    "comparison": {"operator": "gt", "threshold": {"kind": "constant", "value": 0.0}},
                }
            ],
        }
        graph = {
            "nodes": [
                _node(
                    "entry",
                    {
                        "kind": "trigger",
                        "name": "主入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 300,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node(
                    "secs",
                    {
                        "kind": "securities",
                        "securities": [
                            {"market": "SZ", "code": code, "name": f"股{code}"}
                            for code in ("000001", "000002", "000003", "000004", "000005")
                        ],
                    },
                ),
                _node(
                    "stats_node",
                    {
                        "kind": "compute",
                        "fields": [
                            {"kind": "field", "name": "member_cnt", "value": {"kind": "set_stat", "stat": "count"}},
                            {
                                "kind": "field",
                                "name": "up_cnt",
                                "value": {"kind": "set_stat", "stat": "match_count", "condition": up_cond},
                            },
                            {
                                "kind": "field",
                                "name": "up_ratio",
                                "unit": "percent",
                                "value": {"kind": "set_stat", "stat": "match_ratio", "condition": up_cond},
                            },
                            {
                                "kind": "field",
                                "name": "avg_last",
                                "unit": "yuan",
                                "value": {
                                    "kind": "set_stat",
                                    "stat": "avg",
                                    "target": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                            },
                        ],
                    },
                    name="集合统计",
                ),
                _node(
                    "rt_up",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "rules": [{"port_id": "up", "name": "上涨", "condition": up_cond}],
                    },
                ),
                _node(
                    "budget_node",
                    {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "score_weight",
                                "unit": "percent",
                                "value": {
                                    "kind": "set_stat",
                                    "stat": "share_of_sum",
                                    "target": {"kind": "field", "namespace": "market", "field": "amount"},
                                },
                            },
                            {
                                "kind": "field",
                                "name": "budget",
                                "unit": "yuan",
                                "value": {"kind": "expression", "text": "score_weight * 10000"},
                            },
                        ],
                    },
                    name="固定预算",
                ),
                _node(
                    "drop_b",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "keep",
                                "name": "剔除B",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "last"},
                                            "comparison": {
                                                "operator": "ne",
                                                "threshold": {"kind": "constant", "value": 10.2},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                ),
                _node(
                    "secs_clean",
                    {
                        "kind": "securities",
                        "securities": [{"market": "SZ", "code": "000001", "name": "股000001"}],
                    },
                ),
                _node(
                    "rt_empty",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "none",
                                "name": "空集",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "market", "field": "change_pct"},
                                            "comparison": {
                                                "operator": "gt",
                                                "threshold": {"kind": "constant", "value": 0.5},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                ),
                _node(
                    "empty_stats",
                    {
                        "kind": "compute",
                        "fields": [
                            {"kind": "field", "name": "empty_cnt", "value": {"kind": "set_stat", "stat": "count"}},
                            {
                                "kind": "field",
                                "name": "empty_avg",
                                "value": {
                                    "kind": "set_stat",
                                    "stat": "avg",
                                    "target": {"kind": "field", "namespace": "market", "field": "last"},
                                },
                            },
                            {
                                "kind": "field",
                                "name": "empty_ratio",
                                "value": {"kind": "set_stat", "stat": "match_ratio", "condition": up_cond},
                            },
                        ],
                    },
                ),
            ],
            "edges": [
                _edge("entry", "secs", "start"),
                _edge("entry", "secs_clean", "start"),
                _edge("secs", "stats_node"),
                _edge("stats_node", "rt_up"),
                _edge("rt_up", "budget_node", "data", "up", "in"),
                _edge("budget_node", "drop_b"),
                _edge("secs_clean", "rt_empty"),
                _edge("rt_empty", "empty_stats", "data", "none", "in"),
            ],
        }

        saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev_id, "graph": graph})
        entries = s.call("GET", f"workflows/{wid}/entries")["items"]
        entry_id = entries[0]["entry_id"]
        s.call("POST", f"workflows/{wid}/entries/{entry_id}/resume")
        run = s.call(
            "POST",
            f"workflows/{wid}/entries/{entry_id}/runs",
            {"revision_id": saved["revision_id"]},
        )
        final_run = _wait_run_done(s, run["run_id"], expected_status="partial")
        assert final_run["status"] == "partial"

        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run['run_id']}/results")["items"]}

        stats_map = {st["label"]: st for st in results["stats_node"]["set_stats"]}
        assert stats_map["member_cnt"]["value"] == pytest.approx(5.0)
        assert (stats_map["member_cnt"]["valid_count"], stats_map["member_cnt"]["missing_count"]) == (5, 0)
        assert stats_map["up_cnt"]["value"] == pytest.approx(3.0)
        assert (stats_map["up_cnt"]["valid_count"], stats_map["up_cnt"]["missing_count"]) == (4, 1)
        assert stats_map["up_ratio"]["value"] == pytest.approx(0.75)
        assert (stats_map["up_ratio"]["valid_count"], stats_map["up_ratio"]["missing_count"]) == (4, 1)
        assert stats_map["up_ratio"]["denominator"] == pytest.approx(4.0)
        assert stats_map["avg_last"]["valid_count"] == 4
        assert stats_map["avg_last"]["missing_count"] == 1

        rt_ports = {p["port_id"]: p for p in results["rt_up"]["ports"]}
        assert rt_ports["up"]["total"] == 3
        assert rt_ports["up"]["input_total"] == 5
        assert rt_ports["up"]["hit_ratio"] == pytest.approx(0.60)
        assert rt_ports["other"]["total"] == 1
        assert rt_ports["other"]["hit_ratio"] == pytest.approx(0.20)
        assert rt_ports["incomputable"]["total"] == 1
        assert rt_ports["incomputable"]["hit_ratio"] == pytest.approx(0.20)

        up_port = s.call("GET", f"runs/{run['run_id']}/nodes/rt_up/ports/up")
        assert up_port["hit_ratio"] == pytest.approx(0.60)
        assert up_port["input_total"] == 5

        kept_members = s.call("GET", f"runs/{run['run_id']}/nodes/drop_b/ports/keep/members")["items"]
        assert [m["subject"]["code"] for m in kept_members] == ["000001", "000003"]
        by_code = {
            m["subject"]["code"]: {
                cf["name"]: cf for cf in m["computed_fields"] if cf["source_node_id"] == "budget_node"
            }
            for m in kept_members
        }
        assert by_code["000001"]["score_weight"]["value"] == pytest.approx(0.60)
        assert by_code["000001"]["budget"]["value"] == pytest.approx(6000.0)
        assert by_code["000003"]["score_weight"]["value"] == pytest.approx(0.10)
        assert by_code["000003"]["budget"]["value"] == pytest.approx(1000.0)

        empty_stats = {st["label"]: st for st in results["empty_stats"]["set_stats"]}
        assert empty_stats["empty_cnt"]["value"] == pytest.approx(0.0)
        assert empty_stats["empty_cnt"]["problem"] is None
        assert empty_stats["empty_avg"]["value"] is None and empty_stats["empty_avg"]["problem"] is not None
        assert empty_stats["empty_ratio"]["value"] is None and empty_stats["empty_ratio"]["problem"] is not None


def test_http_sort_lexicographic_weighted_inline_top_n_blocking_and_take_preserves_ranks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "sort_take")
    fail_all = {"enabled": False}

    def custom_quote_many(
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...] = (),
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        del deadline, fields, stop
        now = scene.clock.now()
        if fail_all["enabled"]:
            return {sec: Problem("missing_input", f"{sec.code} 缺失行情", subject=sec) for sec in securities}
        spec = {
            "000001": (50.0, 100.0),
            "000002": (40.0, 400.0),
            "000003": (30.0, 500.0),
            "000004": (30.0, 200.0),
            "000005": (10.0, 100.0),
        }
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            last, amt = spec[sec.code]
            out[sec] = _make_quote(sec, now, last, 10.0, amount=amt)
        return out

    monkeypatch.setattr(scene.market_capability, "quote_many", custom_quote_many)

    with scene.open() as s:
        wf = s.call("POST", "workflows", {"name": "排序与截取验收"})
        wid = wf["workflow_id"]
        rev_id = wf["revision_id"]

        graph = {
            "nodes": [
                _node(
                    "entry",
                    {
                        "kind": "trigger",
                        "name": "主入口",
                        "schedule": {"mode": "manual"},
                        "run_seconds": 300,
                        "result_seconds": 60,
                        "plan_seconds": 60,
                    },
                ),
                _node(
                    "secs",
                    {
                        "kind": "securities",
                        "securities": [
                            {"market": "SZ", "code": code, "name": f"股{code}"}
                            for code in ("000001", "000002", "000003", "000004", "000005")
                        ],
                    },
                ),
                _node(
                    "sort_lex",
                    {
                        "kind": "sort",
                        "method": "lexicographic",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                                "direction": "descending",
                                "weight": 1,
                            },
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "amount"},
                                "direction": "descending",
                                "weight": 1,
                            },
                        ],
                    },
                ),
                _node(
                    "drop_r2",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "kept",
                                "name": "删第2名",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "sort", "field": "rank"},
                                            "comparison": {
                                                "operator": "ne",
                                                "threshold": {"kind": "constant", "value": 2},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                ),
                _node("take3", {"kind": "take", "count": 3}),
                _node(
                    "sort_weighted_top3",
                    {
                        "kind": "sort",
                        "method": "weighted",
                        "top_n": 3,
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "amount"},
                                "direction": "descending",
                                "weight": 3,
                            },
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                                "direction": "descending",
                                "weight": 1,
                            },
                        ],
                    },
                ),
                _node(
                    "sort_weighted_full",
                    {
                        "kind": "sort",
                        "method": "weighted",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "amount"},
                                "direction": "descending",
                                "weight": 3,
                            },
                            {
                                "value": {"kind": "field", "namespace": "market", "field": "last"},
                                "direction": "descending",
                                "weight": 1,
                            },
                        ],
                    },
                ),
                _node("take3_weighted", {"kind": "take", "count": 3}),
            ],
            "edges": [
                _edge("entry", "secs", "start"),
                _edge("secs", "sort_lex"),
                _edge("sort_lex", "drop_r2"),
                _edge("drop_r2", "take3", "data", "kept", "in"),
                _edge("secs", "sort_weighted_top3"),
                _edge("secs", "sort_weighted_full"),
                _edge("sort_weighted_full", "take3_weighted"),
            ],
        }

        saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev_id, "graph": graph})
        entry_id = s.call("GET", f"workflows/{wid}/entries")["items"][0]["entry_id"]
        s.call("POST", f"workflows/{wid}/entries/{entry_id}/resume")

        run1 = s.call(
            "POST",
            f"workflows/{wid}/entries/{entry_id}/runs",
            {"revision_id": saved["revision_id"]},
        )
        assert _wait_run_done(s, run1["run_id"])["status"] == "succeeded"

        lex_members = s.call("GET", f"runs/{run1['run_id']}/nodes/sort_lex/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"], m["score"]) for m in lex_members] == [
            ("000001", 1, None),
            ("000002", 2, None),
            ("000003", 3, None),
            ("000004", 4, None),
            ("000005", 5, None),
        ]

        taken = s.call("GET", f"runs/{run1['run_id']}/nodes/take3/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"]) for m in taken] == [
            ("000001", 1),
            ("000003", 3),
            ("000004", 4),
        ]

        w_inline = s.call("GET", f"runs/{run1['run_id']}/nodes/sort_weighted_top3/ports/out/members")["items"]
        w_take = s.call("GET", f"runs/{run1['run_id']}/nodes/take3_weighted/ports/out/members")["items"]
        assert [(m["subject"]["code"], m["rank"], round(m["score"], 6)) for m in w_inline] == [
            (m["subject"]["code"], m["rank"], round(m["score"], 6)) for m in w_take
        ]
        assert [(m["subject"]["code"], m["rank"], pytest.approx(m["score"])) for m in w_inline] == [
            ("000003", 1, 87.5),
            ("000002", 2, 75.0),
            ("000004", 3, 31.25),
        ]

        fail_all["enabled"] = True
        run2 = s.call(
            "POST",
            f"workflows/{wid}/entries/{entry_id}/runs",
            {"revision_id": saved["revision_id"]},
        )
        _wait_run_done(s, run2["run_id"], expected_status="partial")
        res2 = {r["node_id"]: r for r in s.call("GET", f"runs/{run2['run_id']}/results")["items"]}
        assert res2["sort_lex"]["status"] == "not_computable"
        assert res2["sort_weighted_top3"]["status"] == "not_computable"
        assert res2["take3"]["status"] == "blocked"


def test_http_multi_unit_sort_validation_requires_fixed_unit_or_computed_aggregate(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "multi_unit_sort")
    with scene.open() as s:
        u1 = s.call("POST", "units", {"environment": "live", "name": "甲单元", "max_holdings": 5})["unit_id"]
        u2 = s.call("POST", "units", {"environment": "live", "name": "乙单元", "max_holdings": 5})["unit_id"]
        wf = s.call("POST", "workflows", {"name": "多单元排序校验"})
        wid = wf["workflow_id"]

        bad_graph = {
            "nodes": [
                _node("entry", {"kind": "trigger", "name": "入口", "schedule": {"mode": "manual"}}),
                _node("pos", {"kind": "positions", "unit_ids": [u1, u2]}),
                _node(
                    "sort_bad",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {
                                    "kind": "field",
                                    "namespace": "position",
                                    "field": "shares",
                                    "unit_scope": "current",
                                },
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
            ],
            "edges": [_edge("entry", "pos", "start"), _edge("pos", "sort_bad")],
        }
        bad_resp = s.http.post(f"workflows/{wid}/inspect", json=bad_graph)
        assert bad_resp.status_code == 200
        bad_body = bad_resp.json()
        assert bad_body["valid"] is False
        assert any(issue["node_id"] == "sort_bad" for issue in bad_body["issues"])

        ok_fixed_graph = {
            "nodes": [
                _node("entry", {"kind": "trigger", "name": "入口", "schedule": {"mode": "manual"}}),
                _node("pos", {"kind": "positions", "unit_ids": [u1, u2]}),
                _node(
                    "sort_fixed",
                    {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {
                                    "kind": "field",
                                    "namespace": "position",
                                    "field": "shares",
                                    "unit_scope": "fixed",
                                    "unit_id": u1,
                                },
                                "direction": "descending",
                                "weight": 1,
                            }
                        ],
                    },
                ),
            ],
            "edges": [_edge("entry", "pos", "start"), _edge("pos", "sort_fixed")],
        }
        ok_resp = s.call("POST", f"workflows/{wid}/inspect", ok_fixed_graph)
        assert ok_resp["valid"]
