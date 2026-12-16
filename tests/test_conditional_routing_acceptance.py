"""
条件分流（Spec #242 / #254）全场景跨票离线宿主验收回归测试。

通过真实 HTTP 接口、SQLite 持久化、触发入口授权、交易单元账本与内存替身插件，
端到端验证互斥与独立分流、三值短路、不可计算隔离与替代判断、显式集合汇合、
公共行情故障零泄漏及修改规则/公式重开后的历史回放（不接真实交易终端）。
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from app.plugin_api import History, InputSpec, Problem, Quote, Security
from app.plugin_api.sources import SourceObservation
from contracts.common import Rejected
from tests.terminal_fake import position_fact
from tests.test_trading_journeys import Scene, source, trade
from tests.test_workflow_entry_journeys import edge, node


def _formula_use(
    formula_id: str,
    outputs: list[str],
    *,
    parameters: dict[str, float] | None = None,
    window: int = 1,
) -> dict:
    return {
        "formula_id": formula_id,
        "outputs": outputs,
        "parameters": parameters or {},
        "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": window},
    }


def _compare_item(left: dict, operator: str, threshold: dict, upper: dict | None = None) -> dict:
    return {
        "kind": "compare",
        "left": left,
        "comparison": {"operator": operator, "threshold": threshold, "upper": upper},
    }


def _const(value: float) -> dict:
    return {"kind": "constant", "value": value}


def _formula_op(use: dict, output: str) -> dict:
    return {"kind": "formula", "use": use, "output": output}


def _route_rule(port_id: str, name: str, items: list[dict], *, combine: str = "all", custom_name: bool = True) -> dict:
    return {
        "port_id": port_id,
        "name": name,
        "custom_name": custom_name,
        "condition": {"kind": "group", "combine": combine, "items": items},
    }


def test_tiered_position_return_multi_unit_disconnected_top_and_auth_reopen(tmp_path: Path) -> None:
    """
    离线宿主端到端验收（覆盖场景 1、8、12 及授权/账本保护）：
    1. 25%、15%、5%、缺有效报价四份持仓按收益率 >=20% / >=10% 逐项互斥分流，四路各一份且合计等于输入，
       首路未连接也不落入第二路；
    2. 同股（600001）在甲/乙两个交易单元分别持有不同成本，各自独立判断并独立追溯；
    3. 新入口默认暂停且禁止提交；未授权运行仅计算不交接交易计划，授权后仅合格路径生成固定计划；
       重开工作台后入口自动恢复禁止提交，修改公式/规则名/优先级后回看原轮次仍按原修订与冻结快照展示且零行情请求。
    """
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (
        position_fact("600001", "SH", "200", "200"),
        position_fact("600002", "SH", "100", "100"),
        position_fact("600003", "SH", "100", "100"),
    )
    orig_quote = scene.market_capability.quote

    def tiered_quote(security: Security, deadline: datetime, *, stop=None) -> Quote:
        scene.market_capability.calls.append(("quote", security))
        if security.code == "600003":
            raise Rejected(Problem("missing_input", "缺少有效现价", subject=security))
        prices = {"600001": Decimal("10.50"), "600002": Decimal("11.50")}
        if security.code in prices:
            last = prices[security.code]
            stamp = scene.market_capability._stamp()
            return Quote(
                security=security,
                stamp=stamp,
                last=last,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_pct=(last / Decimal("10.00") - 1) * 100,
                upper_limit=Decimal("12.00"),
                lower_limit=Decimal("8.00"),
                bids=(),
                asks=(),
                book_stamp=scene.market_capability._stamp(),
                high=last,
                volume_shares=Decimal(100000),
                amount=last * Decimal(100000),
                low=last,
                problems=(),
            )
        return orig_quote(security, deadline, stop=stop)

    def tiered_quote_many(securities, deadline, *, fields, stop=None):
        out: dict[Security, Quote | Problem] = {}
        for sec in securities:
            if sec.code == "600003":
                scene.market_capability.calls.append(("quote", sec))
                out[sec] = Problem("missing_input", "缺少有效现价", subject=sec)
            else:
                out[sec] = tiered_quote(sec, deadline, stop=stop)
        return out

    scene.market_capability.quote = tiered_quote  # type: ignore[method-assign]
    scene.market_capability.quote_many = tiered_quote_many  # type: ignore[method-assign]

    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {
                "commission_rate": "0.001",
                "minimum_commission": "5",
                "transfer_fee_rate": "0",
                "stamp_tax_rate": "0.001",
            },
        )
        unit_a = s.call(
            "POST", "units", {"environment": "live", "name": "单元甲", "max_holdings": 5, "allocation": "equal_batch"}
        )["unit_id"]
        unit_b = s.call(
            "POST", "units", {"environment": "live", "name": "单元乙", "max_holdings": 5, "allocation": "equal_batch"}
        )["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
        # 600001 现价 10.50：单元甲成本 8.40（+25%）、单元乙成本 10.00（+5%）
        # 600002 现价 11.50：单元甲成本 10.00（+15%）
        # 600003 缺少现价：单元甲成本 10.00（不可计算）
        alloc_a = s.call(
            "POST",
            "allocations",
            {
                "unit_id": unit_a,
                "cash": 20000,
                "account_snapshot_id": account["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SH", "code": "600001"},
                        "shares": 100,
                        "amount": 840,
                        "fee": 0,
                        "bought": "2026-11-10",
                    },
                    {
                        "security": {"market": "SH", "code": "600002"},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 0,
                        "bought": "2026-11-10",
                    },
                    {
                        "security": {"market": "SH", "code": "600003"},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 0,
                        "bought": "2026-11-10",
                    },
                ],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{alloc_a}/confirm")

        account_after_a = s.call("POST", "account/refresh")["snapshot"]
        alloc_b = s.call(
            "POST",
            "allocations",
            {
                "unit_id": unit_b,
                "cash": 10000,
                "account_snapshot_id": account_after_a["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SH", "code": "600001"},
                        "shares": 100,
                        "amount": 1000,
                        "fee": 0,
                        "bought": "2026-11-12",
                    }
                ],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{alloc_b}/confirm")

        s.call(
            "PUT",
            "formulas/ret_custom",
            {
                "formula_id": "ret_custom",
                "name": "原收益率公式",
                "text": "收益率:持仓收益率;",
                "parameters": [],
                "outputs": [{"name": "收益率", "kind": "number"}],
            },
        )
        ret_use = _formula_use("ret_custom", ["收益率"])

        wf = s.call("POST", "workflows", {"name": "阶梯止盈双单元验收"})
        wf_path = f"workflows/{wf['workflow_id']}"
        revisions_path = f"{wf_path}/revisions"

        # 首路 r_20（至少 20%）故意不连接，验证命中首路的 25% 持仓不落入 r_10；仅 r_10 连到 sell_mid。
        rev1_graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "盘中止盈"}),
                node("pos", {"kind": "positions", "unit_ids": [unit_a, unit_b]}),
                node(
                    "tiers",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_incomputable": False,
                        "rules": [
                            _route_rule(
                                "r_20", "至少20%", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(20))]
                            ),
                            _route_rule(
                                "r_10", "至少10%", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(10))]
                            ),
                        ],
                    },
                ),
                node("sell_mid", trade()),
            ],
            "edges": [
                edge("entry", "pos", "start"),
                edge("pos", "tiers", "data"),
                edge("tiers", "sell_mid", "data", source_port="r_10"),
            ],
        }
        rev1 = s.call("POST", revisions_path, {"expected_revision_id": wf["revision_id"], "graph": rev1_graph})
        rev1_id = rev1["revision_id"]

        # 新入口默认暂停且禁止提交（授权保护未改变）
        entries = s.call("GET", f"{wf_path}/entries")["items"]
        assert len(entries) == 1
        assert (
            entries[0]["paused"] is True
            and entries[0]["live_authorized"] is False
            and entries[0]["simulated_authorized"] is False
        )

        # 仅恢复运行、不授予提交许可：可正常计算四路分流并生成预览计划，不能直接提交
        s.call("POST", f"{wf_path}/resume")
        s.call("POST", f"{wf_path}/entries/entry/resume")
        unauth_run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev1_id})
        s.wait_run(unauth_run["run_id"], expected_status="partial")
        assert s.call("GET", "plans?status=pending")["items"] == []
        preview_plans = s.call("GET", "plans?status=preview")["items"]
        assert len(preview_plans) == 1
        assert s.http.post(f"plans/{preview_plans[0]['plan_id']}/confirm").is_error

        # 授予入口实盘提交许可后再运行：仅 r_10 的 600002（unit_a）生成 1 张待确认卖出计划
        s.call("PUT", f"{wf_path}/entries/entry/authorization", {"environment": "live", "authorized": True})
        auth_run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev1_id})
        s.wait_run(auth_run["run_id"], expected_status="partial")
        run_id = auth_run["run_id"]
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}

        tiers_res = results["tiers"]
        assert tiers_res["input_total"] == 4
        port_totals = {p["port_id"]: p["total"] for p in tiers_res["ports"]}
        assert port_totals == {"r_20": 1, "r_10": 1, "other": 1, "incomputable": 1}
        assert sum(port_totals.values()) == tiers_res["input_total"]

        # 按出口下钻核对归属与单元隔离
        p20 = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/r_20/members")["items"]
        p10 = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/r_10/members")["items"]
        p_other = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/other/members")["items"]
        p_inc = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/incomputable/members")["items"]
        assert [(m["subject"]["unit_id"], m["subject"]["security"]["code"]) for m in p20] == [(unit_a, "600001")]
        assert [(m["subject"]["unit_id"], m["subject"]["security"]["code"]) for m in p10] == [(unit_a, "600002")]
        assert [(m["subject"]["unit_id"], m["subject"]["security"]["code"]) for m in p_other] == [(unit_b, "600001")]
        assert [(m["subject"]["unit_id"], m["subject"]["security"]["code"]) for m in p_inc] == [(unit_a, "600003")]
        assert p_inc[0]["problem"]["code"] == "missing_input"

        plans = s.call("GET", "plans?status=pending")["items"]
        assert [(p["side"], p["position"]["unit_id"], p["position"]["security"]["code"]) for p in plans] == [
            ("sell", unit_a, "600002")
        ]

        independent_graph = {
            "nodes": [
                *rev1_graph["nodes"][:2],
                node("tiers", {**rev1_graph["nodes"][2]["config"], "match_mode": "independent"}),
                node("sell_mid", trade(priority=1)),
                node("sell_high", trade(priority=2)),
            ],
            "edges": [*rev1_graph["edges"], edge("tiers", "sell_high", "data", source_port="r_20")],
        }
        independent_rev = s.call("POST", revisions_path, {"expected_revision_id": rev1_id, "graph": independent_graph})
        independent_id = independent_rev["revision_id"]
        multi_run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": independent_id})["run_id"]
        s.wait_run(multi_run, expected_status="partial")
        (batch,) = s.call("GET", f"batches?run_id={multi_run}")["items"]
        (merged,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        assert (merged["main_node_id"], merged["position"]["security"]["code"], merged["shares"]) == (
            "sell_mid",
            "600001",
            100,
        )
        assert {intent["node_id"] for intent in batch["intents"] if intent["intent_id"] in merged["intent_ids"]} == {
            "sell_mid",
            "sell_high",
        }
        (blocked,) = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        assert blocked["blocking_plan_id"] == plans[0]["plan_id"]

        s.call(
            "PUT",
            "formulas/ret_custom",
            {
                "formula_id": "ret_custom",
                "name": "改后收益率公式",
                "text": "收益率:持仓收益率+50;",
                "parameters": [],
                "outputs": [{"name": "收益率", "kind": "number"}],
            },
        )
        rev2_graph = {
            **rev1_graph,
            "nodes": [
                rev1_graph["nodes"][0],
                rev1_graph["nodes"][1],
                node(
                    "tiers",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_incomputable": False,
                        "rules": [
                            _route_rule(
                                "r_10", "改名十档", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(10))]
                            ),
                            _route_rule(
                                "r_20", "改名二十档", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(20))]
                            ),
                        ],
                    },
                ),
                rev1_graph["nodes"][3],
            ],
        }
        s.call("POST", revisions_path, {"expected_revision_id": independent_id, "graph": rev2_graph})

    # 重开工作台：验证重启重置提交许可、原修订/快照/实测值/双单元成员追溯完好，且零行情/来源/终端请求
    with scene.open() as s, patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal_read:
        assert s.call("POST", "account/refresh")["complete"]
        terminal_read.reset_mock()
        market_before = list(scene.market_capability.calls)
        source_before = list(scene.requests)

        reopened_entries = s.call("GET", f"{wf_path}/entries")["items"]
        assert reopened_entries[0]["live_authorized"] is False and reopened_entries[0]["simulated_authorized"] is False

        orig_rev = s.call("GET", f"{revisions_path}/{rev1_id}")
        orig_tiers = next(n for n in orig_rev["graph"]["nodes"] if n["node_id"] == "tiers")
        assert orig_tiers["config"]["match_mode"] == "exclusive"
        historical = s.call("GET", f"{revisions_path}/{independent_id}")
        assert (
            next(n for n in historical["graph"]["nodes"] if n["node_id"] == "tiers")["config"]["match_mode"]
            == "independent"
        )
        multi_trace = s.call("GET", f"runs/{multi_run}/member-trace?market=SH&code=600001&unit_id={unit_a}")
        assert {hop["port_id"] for hop in multi_trace["hops"] if hop["node_id"] == "tiers"} == {"r_20", "r_10"}
        assert set(multi_trace["node_ids"]) == {"pos", "tiers", "sell_high", "sell_mid"}
        assert [(r["port_id"], r["name"]) for r in orig_tiers["config"]["rules"]] == [
            ("r_20", "至少20%"),
            ("r_10", "至少10%"),
        ]

        reopened_res = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}
        (snap_id,) = reopened_res["tiers"]["snapshot_ids"]
        snap = s.call("GET", f"snapshots/{snap_id}")
        assert (snap["definition"]["name"], snap["definition"]["text"]) == ("原收益率公式", "收益率:持仓收益率;")

        # 同股双单元分别追溯，实测值与停止原因互不混淆
        trace_a = s.call("GET", f"runs/{run_id}/member-trace?market=SH&code=600001&unit_id={unit_a}")
        trace_b = s.call("GET", f"runs/{run_id}/member-trace?market=SH&code=600001&unit_id={unit_b}")
        assert trace_a["node_ids"] == ["pos", "tiers"]
        assert trace_b["node_ids"] == ["pos", "tiers"]
        hop_a = next(h for h in trace_a["hops"] if h["node_id"] == "tiers")
        hop_b = next(h for h in trace_b["hops"] if h["node_id"] == "tiers")
        assert (hop_a["port_id"], hop_a["stop_reason"]) == ("r_20", "matched_rule")
        assert [ev["status"] for ev in hop_a["evaluations"]] == ["matched", "not_evaluated"]
        assert hop_a["evaluations"][0]["condition"]["items"][0]["measurement"]["left_value"] == 25.0
        assert hop_a["evaluations"][1]["condition"]["items"][0]["measurement"] is None

        assert (hop_b["port_id"], hop_b["stop_reason"]) == ("other", "fallback_other")
        assert [ev["status"] for ev in hop_b["evaluations"]] == ["not_matched", "not_matched"]
        assert hop_b["evaluations"][0]["condition"]["items"][0]["measurement"]["left_value"] == 5.0

        trace_inc = s.call("GET", f"runs/{run_id}/member-trace?market=SH&code=600003&unit_id={unit_a}")
        hop_inc = next(h for h in trace_inc["hops"] if h["node_id"] == "tiers")
        assert (hop_inc["port_id"], hop_inc["stop_reason"]) == ("incomputable", "incomputable")
        assert hop_inc["problem"]["code"] == "missing_input"

        assert scene.market_capability.calls == market_before
        assert scene.requests == source_before
        terminal_read.assert_not_called()


def test_short_circuit_high_priority_unknown_and_public_market_failure_isolation(tmp_path: Path) -> None:
    """
    离线宿主端到端验收（覆盖场景 2、3、9）：
    1. 三值逻辑短路：UNKNOWN AND FALSE -> not_matched，UNKNOWN OR TRUE -> matched，
       FALSE AND expensive -> not_matched 且不请求 expensive 所需历史行情，明细标为 not_evaluated；
    2. 高优先级规则整体 UNKNOWN 时立即停止后续规则（即便低优先级可命中），嵌套组与多输出遵守同一三值规则；
    3. 部分成员已算完后发生公共行情故障，整节点以 read_failed 失败，无任何可消费出口结果，不转为全员未知且零交易意图泄漏。
    """
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002", "000003"]
    orig_history = scene.market_capability.history
    fail_public_after_first = {"enabled": False}
    expensive_window = 20

    def controlled_history(
        security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, stop=None
    ) -> History:
        if fail_public_after_first["enabled"] and security.code == "000002":
            scene.market_capability.calls.append(("history_public_fail", (security, spec.window)))
            raise Rejected(Problem("read_failed", "公共行情通道中断"))
        if spec.window == 5 and security.code in ("000001", "000002"):
            scene.market_capability.calls.append(("history_short", (security, spec.window)))
            raise Rejected(Problem("history_short", "历史不足 5 根", subject=security))
        return orig_history(security, spec, as_of, deadline, stop=stop)

    scene.market_capability.history = controlled_history  # type: ignore[method-assign]

    with scene.open() as s:
        unit = s.setup_unit("短路与故障单元", 50000)

        def put_formula(fid: str, name: str, text: str, outputs: list[dict], window: int = 1) -> dict:
            s.call(
                "PUT",
                f"formulas/{fid}",
                {"formula_id": fid, "name": name, "text": text, "parameters": [], "outputs": outputs},
            )
            return _formula_use(fid, [o["name"] for o in outputs], window=window)

        ma5_use = put_formula("f_ma5", "短期均线", "均线:MA(C,5);", [{"name": "均线", "kind": "number"}], window=5)
        exp_use = put_formula(
            "f_exp", "昂贵均线", "长均:MA(C,20);", [{"name": "长均", "kind": "number"}], window=expensive_window
        )
        quote_use = put_formula("f_last", "现价", "现价:DYNAINFO(7);", [{"name": "现价", "kind": "number"}], window=1)
        multi_use = put_formula(
            "f_multi",
            "双输出",
            "短均:MA(C,5);\n现:DYNAINFO(7);",
            [{"name": "短均", "kind": "number"}, {"name": "现", "kind": "number"}],
            window=5,
        )

        # 规则 1：嵌套 (UNKNOWN OR TRUE) 校验，000001(现价10): (MA5>=0 OR 现价>=10) => UNKNOWN OR TRUE => matched!
        #         000002(现价11): 改为在规则 1 下 (MA5>=0 AND 现价<10) => UNKNOWN AND FALSE => not_matched!
        #         000003(现价12): (现价<10 AND 昂贵MA20>=0) => FALSE AND expensive => not_matched 且零 MA20 请求!
        # 为清晰分别断言三类行为，用两个独立分流节点挂在同一入口下，共享本轮输入：
        # - rt_kleene：测试 UNKNOWN AND FALSE、UNKNOWN OR TRUE、FALSE AND expensive
        # - rt_stop：测试高优先级 UNKNOWN（嵌套组+多输出）立即拦截，不评价可命中的低优先级规则
        wf = s.call("POST", "workflows", {"name": "短路与公共故障验收"})
        wf_path = f"workflows/{wf['workflow_id']}"

        rt_kleene = node(
            "rt_kleene",
            {
                "kind": "route",
                "match_mode": "exclusive",
                "show_incomputable": True,
                "rules": [
                    # 规则 1：MA5>=0 AND 现价==99
                    #   000001/000002: UNKNOWN AND FALSE => not_matched（未知不短路，继续求值后项得 FALSE）
                    #   000003: TRUE AND FALSE => not_matched
                    _route_rule(
                        "r_u_and_f",
                        "未知且否",
                        [
                            _compare_item(_formula_op(ma5_use, "均线"), "ge", _const(0)),
                            _compare_item(_formula_op(quote_use, "现价"), "eq", _const(99)),
                        ],
                        combine="all",
                    ),
                    # 规则 2：现价==99 AND MA20>=0
                    #   全部成员：FALSE AND expensive => not_matched，短路跳过 MA20（零行情请求、明细标 not_evaluated）
                    _route_rule(
                        "r_f_and_exp",
                        "否且昂贵",
                        [
                            _compare_item(_formula_op(quote_use, "现价"), "eq", _const(99)),
                            _compare_item(_formula_op(exp_use, "长均"), "ge", _const(0)),
                        ],
                        combine="all",
                    ),
                    # 规则 3：MA5>=0 OR 现价==10
                    #   000001: UNKNOWN OR TRUE => matched
                    #   000002: UNKNOWN OR FALSE => not_computable（进入不可计算）
                    #   000003: TRUE OR ... => matched（第二项短路为 not_evaluated）
                    _route_rule(
                        "r_u_or_t",
                        "未知或是",
                        [
                            _compare_item(_formula_op(ma5_use, "均线"), "ge", _const(0)),
                            _compare_item(_formula_op(quote_use, "现价"), "eq", _const(10)),
                        ],
                        combine="any",
                    ),
                ],
            },
        )
        rt_stop = node(
            "rt_stop",
            {
                "kind": "route",
                "match_mode": "exclusive",
                "show_incomputable": True,
                "rules": [
                    # 规则 1：多输出 AND（短均>=0 AND 现>=10），对 000001/000002 均为 UNKNOWN AND TRUE => UNKNOWN
                    _route_rule(
                        "r_hi_unknown",
                        "高优多输出未知",
                        [
                            {
                                "kind": "formula",
                                "use": multi_use,
                                "combine": "all",
                                "comparisons": {
                                    "短均": {"operator": "ge", "threshold": _const(0), "upper": None},
                                    "现": {"operator": "ge", "threshold": _const(10), "upper": None},
                                },
                            }
                        ],
                    ),
                    # 规则 2：现价>=10，对全部成员本可命中，但高优先级未知成员不能评价到此处
                    _route_rule(
                        "r_lo_match",
                        "低优可命中",
                        [_compare_item(_formula_op(quote_use, "现价"), "ge", _const(10))],
                    ),
                ],
            },
        )
        graph_ok = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "短路入口"}),
                node("src", source("auction_long")),
                rt_kleene,
                rt_stop,
            ],
            "edges": [
                edge("entry", "src", "start"),
                edge("src", "rt_kleene", "data"),
                edge("src", "rt_stop", "data"),
            ],
        }
        rev1 = s.call("POST", f"{wf_path}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph_ok})
        s.call("POST", f"{wf_path}/resume")
        s.call("POST", f"{wf_path}/entries/entry/resume")
        s.call("PUT", f"{wf_path}/entries/entry/authorization", {"environment": "live", "authorized": True})

        scene.market_capability.calls.clear()
        run1 = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev1["revision_id"]})
        s.wait_run(run1["run_id"], expected_status="partial")
        run1_id = run1["run_id"]

        # 确认昂贵公式（window=20）从未发起任何历史行情请求！
        exp_calls = [
            c
            for c in scene.market_capability.calls
            if c[0] == "history" and isinstance(c[1], tuple) and c[1][1].window == expensive_window
        ]
        assert exp_calls == []

        # 验证 rt_kleene：000001/000003 -> r_u_or_t；000002 -> incomputable；全部成员在 r_f_and_exp 短路跳过 MA20
        res1 = {r["node_id"]: r for r in s.call("GET", f"runs/{run1_id}/results")["items"]}
        kleene_ports = {p["port_id"]: p["total"] for p in res1["rt_kleene"]["ports"]}
        assert kleene_ports == {"r_u_and_f": 0, "r_f_and_exp": 0, "r_u_or_t": 2, "other": 0, "incomputable": 1}

        tr1 = s.call("GET", f"runs/{run1_id}/member-trace?market=SZ&code=000001")
        kh1 = next(h for h in tr1["hops"] if h["node_id"] == "rt_kleene")
        assert (kh1["port_id"], kh1["stop_reason"]) == ("r_u_or_t", "matched_rule")
        # 规则 1：UNKNOWN AND FALSE => not_matched
        assert kh1["evaluations"][0]["status"] == "not_matched"
        assert [it["status"] for it in kh1["evaluations"][0]["condition"]["items"]] == ["not_computable", "not_matched"]
        # 规则 2：FALSE AND expensive => not_matched 且昂贵项未求值
        assert kh1["evaluations"][1]["status"] == "not_matched"
        assert [it["status"] for it in kh1["evaluations"][1]["condition"]["items"]] == ["not_matched", "not_evaluated"]
        assert kh1["evaluations"][1]["condition"]["items"][1]["measurement"] is None
        # 规则 3：UNKNOWN OR TRUE => matched
        assert kh1["evaluations"][2]["status"] == "matched"
        assert [it["status"] for it in kh1["evaluations"][2]["condition"]["items"]] == ["not_computable", "matched"]

        tr2 = s.call("GET", f"runs/{run1_id}/member-trace?market=SZ&code=000002")
        kh2 = next(h for h in tr2["hops"] if h["node_id"] == "rt_kleene")
        assert (kh2["port_id"], kh2["stop_reason"]) == ("incomputable", "incomputable")
        assert [ev["status"] for ev in kh2["evaluations"]] == ["not_matched", "not_matched", "not_computable"]

        tr3 = s.call("GET", f"runs/{run1_id}/member-trace?market=SZ&code=000003")
        kh3 = next(h for h in tr3["hops"] if h["node_id"] == "rt_kleene")
        assert (kh3["port_id"], kh3["stop_reason"]) == ("r_u_or_t", "matched_rule")
        f_exp_eval = kh3["evaluations"][1]["condition"]["items"]
        assert [it["status"] for it in f_exp_eval] == ["not_matched", "not_evaluated"]
        assert f_exp_eval[1]["measurement"] is None

        # 验证 rt_stop：000001/000002 高优多输出 UNKNOWN 立即隔离，不评价 r_lo_match；000003 命中 r_hi_unknown
        stop_ports = {p["port_id"]: p["total"] for p in res1["rt_stop"]["ports"]}
        assert stop_ports == {"r_hi_unknown": 1, "r_lo_match": 0, "other": 0, "incomputable": 2}
        sh2 = next(h for h in tr2["hops"] if h["node_id"] == "rt_stop")
        assert (sh2["port_id"], sh2["stop_reason"]) == ("incomputable", "incomputable")
        assert [ev["status"] for ev in sh2["evaluations"]] == ["not_computable", "not_evaluated"]
        assert sh2["evaluations"][0]["condition"]["items"][0]["outputs"] == {
            "短均": "not_computable",
            "现": "matched",
        }

        # 场景 9：部分成员已算完后发生公共行情故障 -> 整节点 read_failed，无任何可消费出口与交易意图泄漏
        graph_pub_fail = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "公共故障入口"}),
                node("src", source("auction_long")),
                node(
                    "rt_pub",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_incomputable": True,
                        "rules": [
                            _route_rule(
                                "r_exp", "长均达标", [_compare_item(_formula_op(exp_use, "长均"), "ge", _const(0))]
                            )
                        ],
                    },
                ),
                node("buy", trade(unit)),
            ],
            "edges": [
                edge("entry", "src", "start"),
                edge("src", "rt_pub", "data"),
                edge("rt_pub", "buy", "data", source_port="r_exp"),
            ],
        }
        rev2 = s.call(
            "POST", f"{wf_path}/revisions", {"expected_revision_id": rev1["revision_id"], "graph": graph_pub_fail}
        )
        fail_public_after_first["enabled"] = True
        run2 = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev2["revision_id"]})
        s.wait_run(run2["run_id"], expected_status="partial")
        res2 = {r["node_id"]: r for r in s.call("GET", f"runs/{run2['run_id']}/results")["items"]}
        assert res2["rt_pub"]["status"] == "read_failed"
        assert res2["rt_pub"]["total"] == 0 and res2["rt_pub"]["skipped_total"] == 0
        assert all(p["status"] == "read_failed" and p["total"] == 0 for p in res2["rt_pub"]["ports"])
        for pid in ("r_exp", "other", "incomputable"):
            assert s.call("GET", f"runs/{run2['run_id']}/nodes/rt_pub/ports/{pid}/members")["items"] == []
        assert res2["buy"]["status"] == "blocked"
        assert s.call("GET", f"batches?run_id={run2['run_id']}")["items"] == []
        assert s.call("GET", "plans")["items"] == []


def test_incomputable_rejudge_four_outcomes_mixed_union_difference_fanout_and_no_legacy_contract(
    tmp_path: Path,
) -> None:
    """
    离线宿主端到端验收（覆盖场景 4、5、6、7、11 及无旧契约核查）：
    1. 节点目录无独立「筛选」节点，/rejected-members 接口返回 404；
    2. 绕过界面直接提交非法端口、无排序能力引用名次、循环、跨入口缺输入及非法异常交易路径，均被 422 拒绝；
    3. 不可计算出口的四种替代判断结局（明确满足、明确兜底、再次未知、纯常量）仅前两者恢复交易资格，后两者不泄漏交易意图；
    4. 空输入/零命中无悬挂等待，同一分流多出口连同一并集与扇出多消费者在同轮不重复请求相同外部依据；
       同股混合正常+受限并集保留正常资格，差集减数未知不误选生成买入计划。
    """
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002", "000003", "000004"]
    orig_source = scene.source
    orig_history = scene.market_capability.history

    def source_with_empty(strategy_id, trading_date, deadline, observed=()):
        if strategy_id == "morning_star":
            return SourceObservation("complete", ())
        return orig_source(strategy_id, trading_date, deadline, observed)

    def selective_history(
        security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, stop=None
    ) -> History:
        # 000002/000003/000004 缺少 MA60；000004 同时缺少 MA10（用于“再次未知”）
        if spec.window == 60 and security.code in ("000002", "000003", "000004"):
            raise Rejected(Problem("history_short", "历史不足 60 根", subject=security))
        if spec.window == 10 and security.code == "000004":
            raise Rejected(Problem("history_short", "历史不足 10 根", subject=security))
        return orig_history(security, spec, as_of, deadline, stop=stop)

    scene.source = source_with_empty  # type: ignore[method-assign]
    scene.market_capability.history = selective_history  # type: ignore[method-assign]

    with scene.open() as s:
        # 无独立筛选节点类型
        palette = s.call("GET", "node-types")
        kinds = {item["kind"] for item in palette}
        assert "route" in kinds and "filter" not in kinds

        unit = s.setup_unit("综合汇合单元", 50000)

        def put_formula(fid: str, name: str, expr: str, window: int = 1) -> dict:
            s.call(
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
            return _formula_use(fid, ["值"], window=window)

        ma60_use = put_formula("ma60", "MA60", "MA(C,60)", window=60)
        ma10_use = put_formula("ma10", "MA10", "MA(C,10)", window=10)
        const_use = put_formula("const1", "纯常量", "MA(1,2)", window=2)
        last_use = put_formula("last_p", "现价", "DYNAINFO(7)", window=1)

        wf = s.call("POST", "workflows", {"name": "非法配置与四结局综合验收"})
        wf_path = f"workflows/{wf['workflow_id']}"
        rev0 = wf["revision_id"]

        # 场景 11：绕过界面直接向保存接口提交 5 类非法配置，均被 422 拒绝
        rank_rule = _route_rule(
            "r_rank",
            "非法名次",
            [_compare_item({"kind": "scalar", "value": "rank"}, "le", _const(2))],
        )
        illegal_payloads = [
            # 1) 非法端口
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node("b", trade(unit)),
                ],
                "edges": [edge("e", "s", "start"), edge("s", "b", "data", source_port="bad_port")],
            },
            # 2) 无排序能力却引用名次
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node("rt", {"kind": "route", "match_mode": "exclusive", "rules": [rank_rule]}),
                ],
                "edges": [edge("e", "s", "start"), edge("s", "rt", "data")],
            },
            # 3) 循环
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node("t1", {"kind": "take", "count": 5}),
                    node("t2", {"kind": "take", "count": 5}),
                ],
                "edges": [edge("e", "s", "start"), edge("t1", "t2", "data"), edge("t2", "t1", "data")],
            },
            # 4) 跨入口缺输入
            {
                "nodes": [
                    node("e1", {"kind": "trigger", "name": "e1"}),
                    node("e2", {"kind": "trigger", "name": "e2"}),
                    node("s1", source("auction_long")),
                    node("s2", source("morning_star")),
                    node("u", {"kind": "set", "operation": "union"}),
                ],
                "edges": [
                    edge("e1", "s1", "start"),
                    edge("e2", "s2", "start"),
                    edge("s1", "u", "data"),
                    edge("s2", "u", "data"),
                ],
            },
            # 5) 不可计算出口经排序直连交易
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node(
                        "rt",
                        {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "show_incomputable": True,
                            "rules": [
                                _route_rule("r1", "ma60", [_compare_item(_formula_op(ma60_use, "值"), "gt", _const(0))])
                            ],
                        },
                    ),
                    node(
                        "so",
                        {
                            "kind": "sort",
                            "method": "single",
                            "terms": [{"use": last_use, "direction": "descending", "weight": 1}],
                        },
                    ),
                    node("b", trade(unit)),
                ],
                "edges": [
                    edge("e", "s", "start"),
                    edge("s", "rt", "data"),
                    edge("rt", "so", "data", source_port="incomputable"),
                    edge("so", "b", "data"),
                ],
            },
        ]
        for bad_graph in illegal_payloads:
            resp = s.http.post(f"{wf_path}/revisions", json={"expected_revision_id": rev0, "graph": bad_graph})
            assert resp.status_code == 422 and resp.json()["code"] == "invalid"

        # 构造综合合法图：
        # - rt_main（MA60>=0）：
        #     000001 -> r_hit（现价 10，MA60 有效）
        #     r_zero（MA60>999）-> 零命中空集
        #     000002/000003/000004 -> incomputable
        # - rt_normal_002（独立正常路径：现价 == 11 -> 000002 正常命中，不经不可计算出口）
        # - rt_alt（对 incomputable 按 MA10>=11.5 替代判断，000002=11->other，000003=12->alt_hit，000004->incomputable 再次未知）
        # - rt_const（对 incomputable 仅用纯常量 1>=1，仍保持受限）
        # - u_mixed：合并 rt_main.r_hit(000001 正常) + rt_normal_002(000002 正常) + rt_main.r_zero(零命中)
        #            + src_empty(空输入) + rt_const.c_ok(000002/000003/000004 受限)
        #   -> buy_mixed：000001 与同股另有正常路径的 000002 放行，仅受限路径的 000003/000004 被运行时拦截！
        # - buy_alt_hit（接 rt_alt.alt_hit）：000003 明确满足恢复资格 -> 生成买入计划。
        # - buy_alt_other（接 rt_alt.other）：000002 明确兜底恢复资格 -> 生成买入计划。
        # - diff_unk：minuend=src_main（全部 4 只），subtrahend=rt_main.r_hit（000001 有效，000002/000003/000004 在减数中为未知）
        #   -> buy_diff：减数未知成员不被误选，零买入计划。
        # - 扇出：rt_main.r_hit 同时连向 u_mixed、take_fan1、take_fan2，验证不重复拉取行情
        valid_graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "综合入口"}),
                node("src_main", source("auction_long")),
                node("src_empty", source("morning_star")),
                node(
                    "rt_main",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_incomputable": True,
                        "rules": [
                            _route_rule(
                                "r_zero", "不可能高档", [_compare_item(_formula_op(ma60_use, "值"), "gt", _const(999))]
                            ),
                            _route_rule(
                                "r_hit", "MA60达标", [_compare_item(_formula_op(ma60_use, "值"), "ge", _const(0))]
                            ),
                        ],
                    },
                ),
                node(
                    "rt_normal_002",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            _route_rule(
                                "n_002",
                                "独立正常000002",
                                [_compare_item(_formula_op(last_use, "值"), "eq", _const(11))],
                            )
                        ],
                    },
                ),
                node(
                    "rt_alt",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_incomputable": True,
                        "rules": [
                            _route_rule(
                                "alt_hit", "MA10高价", [_compare_item(_formula_op(ma10_use, "值"), "ge", _const(11.5))]
                            ),
                        ],
                    },
                ),
                node(
                    "rt_const",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            _route_rule(
                                "c_ok", "纯常量", [_compare_item(_formula_op(const_use, "值"), "ge", _const(1))]
                            )
                        ],
                    },
                ),
                node("u_mixed", {"kind": "set", "operation": "union"}),
                node("take_fan1", {"kind": "take", "count": 2}),
                node("take_fan2", {"kind": "take", "count": 1}),
                node("diff_unk", {"kind": "set", "operation": "difference"}),
                node("buy_mixed", trade(unit, priority=1)),
                node("buy_alt_hit", trade(unit, priority=2)),
                node("buy_alt_other", trade(unit, priority=3)),
                node("buy_diff", trade(unit, priority=4)),
            ],
            "edges": [
                edge("entry", "src_main", "start"),
                edge("entry", "src_empty", "start"),
                edge("src_main", "rt_main", "data"),
                edge("src_main", "rt_normal_002", "data"),
                edge("rt_main", "rt_alt", "data", source_port="incomputable"),
                edge("rt_main", "rt_const", "data", source_port="incomputable"),
                # 同一分流两个出口 + 独立正常 000002 + 空来源 + 纯常量受限路径汇入同一并集
                edge("rt_main", "u_mixed", "data", source_port="r_hit"),
                edge("rt_normal_002", "u_mixed", "data", source_port="n_002"),
                edge("rt_main", "u_mixed", "data", source_port="r_zero"),
                edge("src_empty", "u_mixed", "data"),
                edge("rt_const", "u_mixed", "data", source_port="c_ok"),
                # 同一出口扇出到多个下游消费者
                edge("rt_main", "take_fan1", "data", source_port="r_hit"),
                edge("rt_main", "take_fan2", "data", source_port="r_hit"),
                # 差集减数包含未知归属成员
                edge("src_main", "diff_unk", "data", target_port="minuend"),
                edge("rt_main", "diff_unk", "data", source_port="r_hit", target_port="subtrahend"),
                edge("u_mixed", "buy_mixed", "data"),
                edge("rt_alt", "buy_alt_hit", "data", source_port="alt_hit"),
                edge("rt_alt", "buy_alt_other", "data", source_port="other"),
                edge("diff_unk", "buy_diff", "data"),
            ],
        }
        saved = s.call("POST", f"{wf_path}/revisions", {"expected_revision_id": rev0, "graph": valid_graph})
        s.call("POST", f"{wf_path}/resume")
        s.call("POST", f"{wf_path}/entries/entry/resume")
        s.call("PUT", f"{wf_path}/entries/entry/authorization", {"environment": "live", "authorized": True})

        scene.market_capability.calls.clear()
        run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": saved["revision_id"]})
        s.wait_run(run["run_id"], expected_status="partial")
        run_id = run["run_id"]
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}

        # 旧 /rejected-members 路由不存在
        assert s.http.get(f"results/{results['rt_main']['result_id']}/rejected-members").status_code == 404

        # 空输入、零命中、多消费者均完成无悬挂，且同一证券同一公式窗（MA60）仅请求一次行情
        assert results["src_empty"]["status"] == "succeeded" and results["src_empty"]["total"] == 0
        assert s.call("GET", f"runs/{run_id}/nodes/rt_main/ports/r_zero")["total"] == 0
        assert results["take_fan1"]["total"] == 1 and results["take_fan2"]["total"] == 1
        ma60_000001_calls = [
            c
            for c in scene.market_capability.calls
            if c[0] == "history" and isinstance(c[1], tuple) and c[1][0].code == "000001" and c[1][1].window == 60
        ]
        assert len(ma60_000001_calls) == 1

        # 混合并集放行 000001 与同股另有独立正常路径的 000002；仅受限的 000003/000004 被运行时拦截；差集减数未知零输出
        buy_mixed_members = s.call("GET", f"results/{results['buy_mixed']['result_id']}/members")["items"]
        assert [m["subject"]["code"] for m in buy_mixed_members] == ["000001", "000002"]
        buy_mixed_skipped = s.call("GET", f"results/{results['buy_mixed']['result_id']}/skipped-members")["items"]
        assert sorted(m["subject"]["code"] for m in buy_mixed_skipped) == ["000003", "000004"]

        buy_diff_members = s.call("GET", f"results/{results['buy_diff']['result_id']}/members")["items"]
        assert buy_diff_members == []

        # 替代判断四结局：000003（明确满足）与 000002（明确兜底）恢复资格；000004（再次未知）留在 incomputable 不交易
        assert [
            m["subject"]["code"]
            for m in s.call("GET", f"results/{results['buy_alt_hit']['result_id']}/members")["items"]
        ] == ["000003"]
        assert [
            m["subject"]["code"]
            for m in s.call("GET", f"results/{results['buy_alt_other']['result_id']}/members")["items"]
        ] == ["000002"]
        alt_inc = s.call("GET", f"runs/{run_id}/nodes/rt_alt/ports/incomputable/members")["items"]
        assert [m["subject"]["code"] for m in alt_inc] == ["000004"]

        constant_hits = s.call("GET", f"runs/{run_id}/nodes/rt_const/ports/c_ok/members")["items"]
        assert [member["trade_restricted"] for member in constant_hits] == [True, True, True]

        # 最终计划核对：000004（再次未知/纯常量/差集减数未知）不出现在任何计划中。
        # 单元 max_holdings=2，按优先级的买卖批次规划出 000001 与 000003（或受名额限制的合格目标），不含 000004
        plans = s.call("GET", "plans?status=pending")["items"]
        planned_codes = {p["position"]["security"]["code"] for p in plans}
        assert "000004" not in planned_codes
        assert planned_codes <= {"000001", "000002", "000003"}
        assert "000001" in planned_codes
