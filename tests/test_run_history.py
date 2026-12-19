"""
通过离线宿主的公开接口核对重开后的轮次、画布与公式依据。
"""

from pathlib import Path
from unittest.mock import patch

from tests.test_trading_journeys import Scene, source
from tests.test_workflow_entry_journeys import edge, node


def test_history_keeps_original_revision_formula_and_members_after_reopen(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        w = s.call("POST", "workflows", {"name": "双入口历史"})
        workflow_path = f"workflows/{w['workflow_id']}"
        revisions = workflow_path + "/revisions"
        use = s.formula("1")
        shared = node("shared", source("auction_long"))
        sort = node(
            "sort",
            {"kind": "sort", "method": "single", "terms": [{"use": use, "direction": "descending", "weight": 1}]},
        )
        first = node("first", {"kind": "trigger", "name": "原入口"})
        second = node("second", {"kind": "trigger", "name": "另一入口"})
        graph = {
            "nodes": [first, second, shared, sort],
            "edges": [
                edge("first", "shared", "start"),
                edge("second", "shared", "start"),
                edge("shared", "sort", "data"),
            ],
        }
        original = s.call("POST", revisions, {"graph": graph, "expected_revision_id": w["revision_id"]})
        s.call("POST", workflow_path + "/resume")
        s.call("POST", workflow_path + "/entries/first/resume")
        first_run = s.call("POST", workflow_path + "/entries/first/runs", {"revision_id": original["revision_id"]})
        s.wait_run(first_run["run_id"])

        s.formula("2")
        current = s.call(
            "POST",
            revisions,
            {
                "expected_revision_id": original["revision_id"],
                "graph": {"nodes": [second, shared, sort], "edges": graph["edges"][1:]},
            },
        )
        s.call("POST", workflow_path + "/entries/second/resume")
        second_run = s.call("POST", workflow_path + "/entries/second/runs", {"revision_id": current["revision_id"]})
        s.wait_run(second_run["run_id"])

    with scene.open() as s, patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal_read:
        assert s.call("POST", "account/refresh")["complete"]
        terminal_read.reset_mock()
        source_reads = list(scene.requests)
        market_reads = list(scene.market_capability.calls)
        assert [e["entry_id"] for e in s.call("GET", workflow_path + "/entries")["items"]] == ["second"]
        listed = s.call("GET", workflow_path + "/runs")["items"]
        assert {(r["entry_id"], r["revision_id"]) for r in listed} == {
            ("first", original["revision_id"]),
            ("second", current["revision_id"]),
        }
        for run, rev, value in [(first_run, original, 1), (second_run, current, 2)]:
            run_path = f"runs/{run['run_id']}"
            history = s.call("GET", run_path)
            assert (history["entry_id"], history["revision_id"]) == (run["entry_id"], rev["revision_id"])
            assert s.call("GET", f"{revisions}/{history['revision_id']}") == {
                "workflow_id": w["workflow_id"],
                "revision_id": rev["revision_id"],
                "graph": rev["graph"],
            }
            results = s.call("GET", run_path + "/results")["items"]
            assert {r["node_id"] for r in results} == set(history["node_ids"]) == {"shared", "sort"}
            result = next(r for r in results if r["node_id"] == "sort")
            assert [(p["port_id"], p["status"], p["total"]) for p in result["ports"]] == [("out", "succeeded", 2)]
            port_res = s.call("GET", f"{run_path}/nodes/sort/ports/out")
            assert (port_res["run_id"], port_res["node_id"], port_res["port_id"], port_res["total"]) == (
                run["run_id"],
                "sort",
                "out",
                2,
            )
            (snapshot_id,) = result["snapshot_ids"]
            snapshot = s.call("GET", f"snapshots/{snapshot_id}")
            assert (snapshot["run_id"], snapshot["definition"]["text"]) == (run["run_id"], f"值:{value};")
            members = s.call("GET", f"results/{result['result_id']}/members?offset=1&limit=1")
            assert members["total"] == 2
            assert members["items"][0]["outputs"] == {snapshot_id: {"值": value}}
            port_members = s.call("GET", f"{run_path}/nodes/sort/ports/out/members?offset=1&limit=1")
            assert port_members["total"] == 2
            assert port_members["items"] == members["items"]

        # 入口间不串用：两轮分别绑定各自入口与修订，互查不存在的节点/出口返回 404。
        missing_port = s.http.get(f"runs/{first_run['run_id']}/nodes/sort/ports/nonexistent")
        assert missing_port.status_code == 404
        assert missing_port.json()["code"] == "not_found"

        other = s.call("POST", "workflows", {"name": "其他工作流"})
        missing = s.http.get(f"{revisions}/{other['revision_id']}")
        assert missing.status_code == 404
        failure = missing.json()
        assert failure["code"] == "not_found" and "修订" in failure["message"]
        assert (failure["workflow_id"], failure["revision_id"]) == (w["workflow_id"], other["revision_id"])
        assert scene.requests == source_reads and not scene.window.commands
        assert scene.market_capability.calls == market_reads
        terminal_read.assert_not_called()


def test_port_results_preserve_zero_hit_fanout_and_entry_isolation_after_reopen(tmp_path: Path) -> None:
    """
    端到端核对：同图双入口隔离、单出口多下游复用、零命中空集汇合，以及改图改公式并重开后的原修订按出口历史查询。
    """
    scene = Scene(tmp_path / "port-history")
    with scene.open() as s:
        w = s.call("POST", "workflows", {"name": "出口历史与入口隔离"})
        wf_path = f"workflows/{w['workflow_id']}"
        revisions = wf_path + "/revisions"
        use = s.formula("1")

        # 入口甲：src_a -> flt_hit（命中全部，扇出给 take_1、take_2 与 union）与 flt_zero（零命中空集，接入同一 union）。
        # 入口乙：独立来源与截取，验证入口间结果互不串用。
        entry_a = node("entry_a", {"kind": "trigger", "name": "入口甲"})
        entry_b = node("entry_b", {"kind": "trigger", "name": "入口乙"})
        src_a = node("src_a", source("auction_long"))
        src_b = node("src_b", source("morning_star"))
        flt_hit = node(
            "flt_hit",
            {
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
                                    "kind": "formula",
                                    "use": use,
                                    "comparisons": {
                                        "值": {"operator": "ge", "threshold": {"kind": "constant", "value": 1}}
                                    },
                                    "combine": "all",
                                }
                            ],
                        },
                    }
                ],
            },
        )
        flt_zero = node(
            "flt_zero",
            {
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
                                    "kind": "formula",
                                    "use": use,
                                    "comparisons": {
                                        "值": {"operator": "gt", "threshold": {"kind": "constant", "value": 100}}
                                    },
                                    "combine": "all",
                                }
                            ],
                        },
                    }
                ],
            },
        )
        take_1 = node("take_1", {"kind": "take", "count": 2})
        take_2 = node("take_2", {"kind": "take", "count": 1})
        merged = node("merged", {"kind": "set", "operation": "union"})
        take_b = node("take_b", {"kind": "take", "count": 1})

        rev1_graph = {
            "nodes": [entry_a, entry_b, src_a, src_b, flt_hit, flt_zero, take_1, take_2, merged, take_b],
            "edges": [
                edge("entry_a", "src_a", "start"),
                edge("entry_b", "src_b", "start"),
                edge("src_a", "flt_hit", "data"),
                edge("src_a", "flt_zero", "data"),
                edge("flt_hit", "take_1", "data", source_port="rule-1"),
                edge("flt_hit", "take_2", "data", source_port="rule-1"),
                edge("flt_hit", "merged", "data", source_port="rule-1"),
                edge("flt_zero", "merged", "data", source_port="rule-1"),
                edge("src_b", "take_b", "data"),
            ],
        }
        rev1 = s.call("POST", revisions, {"expected_revision_id": w["revision_id"], "graph": rev1_graph})
        s.call("POST", wf_path + "/resume")
        s.call("POST", wf_path + "/entries/entry_a/resume")
        s.call("POST", wf_path + "/entries/entry_b/resume")

        run_a = s.call("POST", wf_path + "/entries/entry_a/runs", {"revision_id": rev1["revision_id"]})
        run_b = s.call("POST", wf_path + "/entries/entry_b/runs", {"revision_id": rev1["revision_id"]})
        s.wait_run(run_a["run_id"])
        s.wait_run(run_b["run_id"])
        assert s.call("GET", f"runs/{run_a['run_id']}")["status"] == "succeeded"
        assert s.call("GET", f"runs/{run_b['run_id']}")["status"] == "succeeded"

        # 保存新修订：删除入口甲下的 flt_zero 与 merged，且修改公式定义，验证旧轮次查询仍按原修订呈现。
        s.formula("99")
        rev2_graph = {
            "nodes": [entry_b, src_b, take_b],
            "edges": [edge("entry_b", "src_b", "start"), edge("src_b", "take_b", "data")],
        }
        s.call("POST", revisions, {"expected_revision_id": rev1["revision_id"], "graph": rev2_graph})

    with scene.open() as s:
        source_reads = list(scene.requests)
        market_reads = list(scene.market_capability.calls)

        # 入口甲旧轮次保留全部原修订节点与按出口结果（含零命中空集与多消费者复用结果）。
        run_a_results = {item["node_id"]: item for item in s.call("GET", f"runs/{run_a['run_id']}/results")["items"]}
        assert set(run_a_results) == {"src_a", "flt_hit", "flt_zero", "take_1", "take_2", "merged"}
        zero_port = s.call("GET", f"runs/{run_a['run_id']}/nodes/flt_zero/ports/rule-1")
        assert zero_port["status"] == "succeeded" and zero_port["total"] == 0
        assert s.call("GET", f"runs/{run_a['run_id']}/nodes/flt_zero/ports/rule-1/members")["items"] == []
        other_port = s.call("GET", f"runs/{run_a['run_id']}/nodes/flt_zero/ports/other")
        assert other_port["status"] == "succeeded" and other_port["total"] == 2
        merged_members = s.call("GET", f"runs/{run_a['run_id']}/nodes/merged/ports/out/members")["items"]
        take1_members = s.call("GET", f"runs/{run_a['run_id']}/nodes/take_1/ports/out/members")["items"]
        take2_members = s.call("GET", f"runs/{run_a['run_id']}/nodes/take_2/ports/out/members")["items"]
        assert len(merged_members) == len(take1_members) == 2 and len(take2_members) == 1

        # 入口乙旧轮次仅包含入口乙节点，不串用入口甲的节点或出口结果。
        run_b_results = {item["node_id"]: item for item in s.call("GET", f"runs/{run_b['run_id']}/results")["items"]}
        assert set(run_b_results) == {"src_b", "take_b"}
        assert s.http.get(f"runs/{run_b['run_id']}/nodes/flt_hit/ports/rule-1").status_code == 404
        assert s.http.get(f"runs/{run_a['run_id']}/nodes/take_b/ports/out").status_code == 404

        # 重开历史查询不触发任何新来源或行情读取。
        assert scene.requests == source_reads
        assert scene.market_capability.calls == market_reads


def test_member_trace_and_historical_route_revision_preserved_after_reopen(tmp_path: Path) -> None:
    """
    端到端核对：多路分流（命中、未连接命中、零命中、兜底其他、不可计算转替代判断）的输入数、
    每成员反向路径追溯、实测依据与停止原因，并在修改公式/规则名/优先级并重开后仍按原修订与快照展示且零行情请求。
    """
    scene = Scene(tmp_path / "trace-history")
    scene.auction_codes = ["000001", "000002", "600005", "600009"]
    with scene.open() as s:
        s.call(
            "PUT",
            "formulas/f_price",
            {
                "formula_id": "f_price",
                "name": "原收盘名称",
                "text": "价:C;",
                "parameters": [],
                "outputs": [{"name": "价", "kind": "number"}],
            },
        )
        s.call(
            "PUT",
            "formulas/f_div",
            {
                "formula_id": "f_div",
                "name": "原分母检测",
                "text": "值:1/(C-11);",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
            },
        )
        price_use = {
            "formula_id": "f_price",
            "outputs": ["价"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
        }
        div_use = {
            "formula_id": "f_div",
            "outputs": ["值"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 1},
        }

        def cmp_rule(port_id: str, name: str, use_obj: dict, output: str, threshold: float) -> dict:
            return {
                "port_id": port_id,
                "name": name,
                "condition": {
                    "kind": "group",
                    "combine": "all",
                    "items": [
                        {
                            "kind": "compare",
                            "left": {"kind": "formula", "use": use_obj, "output": output},
                            "comparison": {
                                "operator": "ge",
                                "threshold": {"kind": "constant", "value": threshold},
                            },
                        }
                    ],
                },
            }

        w = s.call("POST", "workflows", {"name": "分流追溯与历史回放"})
        wf_path = f"workflows/{w['workflow_id']}"
        revisions = wf_path + "/revisions"

        entry = node("entry", {"kind": "trigger", "name": "主入口"})
        src = node("src", source("auction_long"))
        route_main = node(
            "route_main",
            {
                "kind": "route",
                "match_mode": "exclusive",
                "show_incomputable": True,
                "rules": [
                    cmp_rule("r_high", "高价档", price_use, "价", 16),
                    cmp_rule("r_mid", "中价档", price_use, "价", 13),
                    cmp_rule("r_div", "异常检测", div_use, "值", 1),
                ],
            },
        )
        take_high = node("take_high", {"kind": "take", "count": 5})
        route_alt = node(
            "route_alt",
            {
                "kind": "route",
                "match_mode": "exclusive",
                "rules": [cmp_rule("alt_ok", "替代放行", price_use, "价", 10)],
            },
        )
        e_start = edge("entry", "src", "start")
        e_src = edge("src", "route_main", "data")
        e_high = edge("route_main", "take_high", "data", source_port="r_high")
        e_inc = edge("route_main", "route_alt", "data", source_port="incomputable")
        rev1_graph = {
            "nodes": [entry, src, route_main, take_high, route_alt],
            "edges": [e_start, e_src, e_high, e_inc],
        }
        rev1 = s.call("POST", revisions, {"expected_revision_id": w["revision_id"], "graph": rev1_graph})
        s.call("POST", wf_path + "/resume")
        s.call("POST", wf_path + "/entries/entry/resume")
        run1 = s.call("POST", wf_path + "/entries/entry/runs", {"revision_id": rev1["revision_id"]})
        s.wait_run(run1["run_id"], expected_status="partial")

        # 修改公式名称与表达式、修改规则名并调换优先级，保存新修订
        s.call(
            "PUT",
            "formulas/f_price",
            {
                "formula_id": "f_price",
                "name": "新收盘名称",
                "text": "价:C+100;",
                "parameters": [],
                "outputs": [{"name": "价", "kind": "number"}],
            },
        )
        route_main_v2 = node(
            "route_main",
            {
                "kind": "route",
                "match_mode": "exclusive",
                "show_incomputable": True,
                "rules": [
                    cmp_rule("r_mid", "改名中档", price_use, "价", 13),
                    cmp_rule("r_high", "改名高档", price_use, "价", 16),
                    cmp_rule("r_div", "改名检测", div_use, "值", 1),
                ],
            },
        )
        rev2_graph = {
            "nodes": [entry, src, route_main_v2, take_high, route_alt],
            "edges": [e_start, e_src, e_high, e_inc],
        }
        s.call("POST", revisions, {"expected_revision_id": rev1["revision_id"], "graph": rev2_graph})

    # 重开数据库回看原轮次
    with scene.open() as s:
        source_reads = list(scene.requests)
        market_reads = list(scene.market_capability.calls)

        orig_rev = s.call("GET", f"{wf_path}/revisions/{rev1['revision_id']}")
        orig_route = next(n for n in orig_rev["graph"]["nodes"] if n["node_id"] == "route_main")
        assert [(r["port_id"], r["name"]) for r in orig_route["config"]["rules"]] == [
            ("r_high", "高价档"),
            ("r_mid", "中价档"),
            ("r_div", "异常检测"),
        ]

        res_by_node = {r["node_id"]: r for r in s.call("GET", f"runs/{run1['run_id']}/results")["items"]}
        assert res_by_node["route_main"]["input_total"] == 4
        ports_map = {p["port_id"]: p for p in res_by_node["route_main"]["ports"]}
        assert {pid: p["total"] for pid, p in ports_map.items()} == {
            "r_high": 1,
            "r_mid": 1,
            "r_div": 0,
            "other": 1,
            "incomputable": 1,
        }
        assert res_by_node["route_alt"]["input_total"] == 1

        # 冻结快照保持原名称与原公式文本
        for sid in res_by_node["route_main"]["snapshot_ids"]:
            snap = s.call("GET", f"snapshots/{sid}")
            if snap["use"]["formula_id"] == "f_price":
                assert snap["definition"]["name"] == "原收盘名称"
                assert snap["definition"]["text"] == "价:C;"

        # 1) 600009 命中 r_high -> take_high；后续规则未求值且无虚构实测值
        tr_high = s.call("GET", f"runs/{run1['run_id']}/member-trace?market=SH&code=600009")
        assert tr_high["subject"] == {"market": "SH", "code": "600009", "name": "样本"}
        assert tr_high["revision_id"] == rev1["revision_id"]
        assert tr_high["node_ids"] == ["src", "route_main", "take_high"]
        assert tr_high["edge_ids"] == [e_src["edge_id"], e_high["edge_id"]]
        rm_hop = next(h for h in tr_high["hops"] if h["node_id"] == "route_main")
        assert rm_hop["port_id"] == "r_high"
        assert rm_hop["matched_port_id"] == "r_high"
        assert rm_hop["stop_reason"] == "matched_rule"
        assert [ev["status"] for ev in rm_hop["evaluations"]] == ["matched", "not_evaluated", "not_evaluated"]
        assert rm_hop["evaluations"][0]["condition"]["items"][0]["measurement"] == {
            "left_value": 18.0,
            "right_value": 16.0,
            "upper_value": None,
        }
        assert rm_hop["evaluations"][1]["condition"]["items"][0]["measurement"] is None
        assert rm_hop["evaluations"][2]["condition"]["items"][0]["measurement"] is None

        # 2) 600005 命中未连接出口 r_mid
        tr_mid = s.call("GET", f"runs/{run1['run_id']}/member-trace?market=SH&code=600005")
        assert tr_mid["node_ids"] == ["src", "route_main"]
        assert tr_mid["edge_ids"] == [e_src["edge_id"]]
        mid_hop = next(h for h in tr_mid["hops"] if h["node_id"] == "route_main")
        assert mid_hop["port_id"] == "r_mid"
        assert mid_hop["stop_reason"] == "matched_rule"
        assert [ev["status"] for ev in mid_hop["evaluations"]] == ["not_matched", "matched", "not_evaluated"]
        assert mid_hop["evaluations"][2]["condition"]["items"][0]["measurement"] is None

        # 3) 000001 落入兜底 other
        tr_other = s.call("GET", f"runs/{run1['run_id']}/member-trace?market=SZ&code=000001")
        assert tr_other["node_ids"] == ["src", "route_main"]
        other_hop = next(h for h in tr_other["hops"] if h["node_id"] == "route_main")
        assert other_hop["port_id"] == "other"
        assert other_hop["stop_reason"] == "fallback_other"
        assert [ev["status"] for ev in other_hop["evaluations"]] == ["not_matched", "not_matched", "not_matched"]

        # 4) 000002 在 r_div 不可计算 -> 走 incomputable -> route_alt 替代放行
        tr_inc = s.call("GET", f"runs/{run1['run_id']}/member-trace?market=SZ&code=000002")
        assert tr_inc["node_ids"] == ["src", "route_main", "route_alt"]
        assert tr_inc["edge_ids"] == [e_src["edge_id"], e_inc["edge_id"]]
        inc_hop = next(h for h in tr_inc["hops"] if h["node_id"] == "route_main")
        assert inc_hop["port_id"] == "incomputable"
        assert inc_hop["stop_reason"] == "incomputable"
        assert inc_hop["problem"]["code"] == "division_by_zero"
        alt_hop = next(h for h in tr_inc["hops"] if h["node_id"] == "route_alt")
        assert alt_hop["port_id"] == "alt_ok"
        assert alt_hop["stop_reason"] == "matched_rule"
        assert alt_hop["trade_restricted"] is False

        # 全程回看零来源、零行情请求
        assert scene.requests == source_reads
        assert scene.market_capability.calls == market_reads
