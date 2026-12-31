from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest
from tradedag_sdk import History, InputSpec, Problem, Quote, Rejected, Security
from tradedag_sdk.sources import SourceObservation

from tests.scenarios.test_workflow_entry_journeys import edge, node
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


def _formula_use(
    formula_id: str,
    outputs: list[str],
    *,
    parameters: dict[str, float] | None = None,
    inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "formula_id": formula_id,
        "outputs": outputs,
        "parameters": {k: {"kind": "constant", "value": v} for k, v in (parameters or {}).items()},
        "inputs": inputs,
    }


def _compare_item(
    left: dict[str, Any], operator: str, threshold: dict[str, Any], upper: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "kind": "compare",
        "left": left,
        "comparison": {"operator": operator, "threshold": threshold, "upper": upper},
    }


def _const(value: float) -> dict[str, Any]:
    return {"kind": "constant", "value": value}


def _formula_op(use: dict[str, Any], output: str) -> dict[str, Any]:
    return {"kind": "formula", "use": use, "output": output}


def _route_rule(
    port_id: str,
    name: str,
    items: list[dict[str, Any]],
    *,
    combine: str = "all",
    custom_name: bool = True,
) -> dict[str, Any]:
    return {
        "port_id": port_id,
        "name": name,
        "custom_name": custom_name,
        "condition": {"kind": "group", "combine": combine, "items": items},
    }


def test_tiered_position_return_multi_unit_disconnected_top_and_auth_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.window.holdings = (
        position_fact("600001", "SH", "200", "200"),
        position_fact("600002", "SH", "100", "100"),
        position_fact("600003", "SH", "100", "100"),
    )
    orig_quotes = scene.market_capability.quotes

    def tiered_quotes(
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Problem]:
        want_book = "book" in fields
        out: dict[Security, Quote | Problem] = {}
        fallback_secs: list[Security] = []
        prices = {"600001": Decimal("10.50"), "600002": Decimal("11.50")}
        for sec in securities:
            scene.market_capability.calls.append(("quotes", sec))
            if sec.code == "600003":
                out[sec] = Problem("missing_input", "缺少有效现价", subject=sec)
            elif sec.code in prices:
                last = prices[sec.code]
                stamp = scene.market_capability._stamp()
                out[sec] = Quote(
                    security=sec,
                    stamp=stamp,
                    last=last,
                    open=Decimal("10.00"),
                    previous_close=Decimal("10.00"),
                    change_rate=last / Decimal("10.00") - 1,
                    bids=(),
                    asks=(),
                    book_stamp=scene.market_capability._stamp() if want_book else None,
                    high=last,
                    volume_shares=Decimal(100000),
                    amount=last * Decimal(100000),
                    low=last,
                    problems=(),
                )
            else:
                fallback_secs.append(sec)
        if fallback_secs:
            out.update(orig_quotes(tuple(fallback_secs), deadline, fields=fields, stop=stop))
        return out

    monkeypatch.setattr(scene.market_capability, "quotes", tiered_quotes)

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
        unit_a = s.call("POST", "units", {"environment": "live", "name": "单元甲", "max_holdings": 5})["unit_id"]
        unit_b = s.call("POST", "units", {"environment": "live", "name": "单元乙", "max_holdings": 5})["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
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
                                "r_20", "至少20%", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(0.2))]
                            ),
                            _route_rule(
                                "r_10", "至少10%", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(0.1))]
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

        entries = s.call("GET", f"{wf_path}/entries")["items"]
        assert len(entries) == 1
        assert (
            entries[0]["paused"] is True
            and entries[0]["live_authorized"] is False
            and entries[0]["simulated_authorized"] is False
        )

        s.call("POST", f"{wf_path}/resume")
        s.call("POST", f"{wf_path}/entries/entry/resume")
        unauth_run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev1_id})
        s.wait_run(unauth_run["run_id"], expected_status="partial")
        assert s.call("GET", "plans?status=pending")["items"] == []
        preview_plans = s.call("GET", "plans?status=preview")["items"]
        assert len(preview_plans) == 1
        assert s.http.post(f"plans/{preview_plans[0]['plan_id']}/confirm").is_error

        s.call("PUT", f"{wf_path}/entries/entry/authorization", {"environment": "live", "authorized": True})
        auth_run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev1_id})
        s.wait_run(auth_run["run_id"], expected_status="partial")
        run_id = auth_run["run_id"]
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}

        tiers_res = results["tiers"]
        assert tiers_res["input_total"] == 3
        port_totals = {p["port_id"]: p["total"] for p in tiers_res["ports"]}
        assert port_totals == {"r_20": 1, "r_10": 1, "other": 1, "incomputable": 1}

        p20 = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/r_20/members")["items"]
        p10 = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/r_10/members")["items"]
        p_other = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/other/members")["items"]
        p_inc = s.call("GET", f"runs/{run_id}/nodes/tiers/ports/incomputable/members")["items"]
        assert [([h["unit_id"] for h in m["holdings"]], m["subject"]["code"]) for m in p20] == [([unit_a], "600001")]
        assert [([h["unit_id"] for h in m["holdings"]], m["subject"]["code"]) for m in p10] == [([unit_a], "600002")]
        assert [([h["unit_id"] for h in m["holdings"]], m["subject"]["code"]) for m in p_other] == [
            ([unit_b], "600001")
        ]
        assert [([h["unit_id"] for h in m["holdings"]], m["subject"]["code"]) for m in p_inc] == [([unit_a], "600003")]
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
                                "r_10", "改名十档", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(0.1))]
                            ),
                            _route_rule(
                                "r_20", "改名二十档", [_compare_item(_formula_op(ret_use, "收益率"), "ge", _const(0.2))]
                            ),
                        ],
                    },
                ),
                rev1_graph["nodes"][3],
            ],
        }
        s.call("POST", revisions_path, {"expected_revision_id": independent_id, "graph": rev2_graph})

    with scene.open() as s, patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal_read:
        assert s.call("POST", "account/refresh")["complete"]
        terminal_read.reset_mock()
        market_before = list(scene.market_capability.calls)
        source_before = list(scene.requests)

        reopened_entries = s.call("GET", f"{wf_path}/entries")["items"]
        assert reopened_entries[0]["live_authorized"] is True and reopened_entries[0]["simulated_authorized"] is False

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

        trace_a = s.call("GET", f"runs/{run_id}/member-trace?market=SH&code=600001&unit_id={unit_a}")
        trace_b = s.call("GET", f"runs/{run_id}/member-trace?market=SH&code=600001&unit_id={unit_b}")
        assert trace_a["node_ids"] == ["pos", "tiers"]
        assert trace_b["node_ids"] == ["pos", "tiers"]
        hop_a = next(h for h in trace_a["hops"] if h["node_id"] == "tiers")
        hop_b = next(h for h in trace_b["hops"] if h["node_id"] == "tiers")
        assert (hop_a["port_id"], hop_a["stop_reason"]) == ("r_20", "matched_rule")
        assert [ev["status"] for ev in hop_a["evaluations"]] == ["matched", "not_evaluated"]
        assert hop_a["evaluations"][0]["condition"]["items"][0]["measurement"]["left_value"] == pytest.approx(0.25)
        assert hop_a["evaluations"][1]["condition"]["items"][0]["measurement"] is None

        assert (hop_b["port_id"], hop_b["stop_reason"]) == ("other", "fallback_other")
        assert [ev["status"] for ev in hop_b["evaluations"]] == ["not_matched", "not_matched"]
        assert hop_b["evaluations"][0]["condition"]["items"][0]["measurement"]["left_value"] == pytest.approx(0.05)

        trace_inc = s.call("GET", f"runs/{run_id}/member-trace?market=SH&code=600003&unit_id={unit_a}")
        hop_inc = next(h for h in trace_inc["hops"] if h["node_id"] == "tiers")
        assert (hop_inc["port_id"], hop_inc["stop_reason"]) == ("incomputable", "incomputable")
        assert hop_inc["problem"]["code"] == "missing_input"

        assert scene.market_capability.calls == market_before
        assert scene.requests == source_before
        terminal_read.assert_not_called()


def test_short_circuit_high_priority_unknown_and_public_market_failure_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002", "000003"]
    orig_histories = scene.market_capability.histories
    fail_public_after_first = {"enabled": False}
    expensive_window = 20

    def controlled_histories(
        securities: tuple[Security, ...], spec: InputSpec, as_of: datetime, deadline: datetime, *, stop: Any = None
    ) -> dict[Security, History | Problem]:
        if fail_public_after_first["enabled"] and any(sec.code == "000002" for sec in securities):
            target = next(sec for sec in securities if sec.code == "000002")
            scene.market_capability.calls.append(("history_public_fail", (target, spec.window)))
            raise Rejected(Problem("read_failed", "公共行情通道中断"))
        out = orig_histories(securities, spec, as_of, deadline, stop=stop)
        if spec.window == 5:
            for sec in securities:
                if sec.code in ("000001", "000002"):
                    scene.market_capability.calls.append(("history_short", (sec, spec.window)))
                    out[sec] = Problem("history_short", "历史不足 5 根", subject=sec)
        return out

    monkeypatch.setattr(scene.market_capability, "histories", controlled_histories)

    with scene.open() as s:
        unit = s.setup_unit("短路与故障单元", 50000)

        def put_formula(
            fid: str, name: str, text: str, outputs: list[dict[str, Any]], window: int | None = None
        ) -> dict[str, Any]:
            saved = s.call(
                "PUT",
                f"formulas/{fid}",
                {"formula_id": fid, "name": name, "text": text, "parameters": [], "outputs": outputs},
            )
            req = saved["definition"]["input_requirement"]
            inputs = (
                None
                if req["mode"] == "none"
                else {
                    "period": "day",
                    "adjustment": "none",
                    "include_in_progress": False,
                    "window": (window or 120) if req["uses_recursive_window"] else None,
                }
            )
            return _formula_use(fid, [o["name"] for o in outputs], inputs=inputs)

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

        wf = s.call("POST", "workflows", {"name": "短路与公共故障验收"})
        wf_path = f"workflows/{wf['workflow_id']}"

        rt_kleene = node(
            "rt_kleene",
            {
                "kind": "route",
                "match_mode": "exclusive",
                "show_incomputable": True,
                "rules": [
                    _route_rule(
                        "r_u_and_f",
                        "未知且否",
                        [
                            _compare_item(_formula_op(ma5_use, "均线"), "ge", _const(0)),
                            _compare_item(_formula_op(quote_use, "现价"), "eq", _const(99)),
                        ],
                        combine="all",
                    ),
                    _route_rule(
                        "r_f_and_exp",
                        "否且昂贵",
                        [
                            _compare_item(_formula_op(quote_use, "现价"), "eq", _const(99)),
                            _compare_item(_formula_op(exp_use, "长均"), "ge", _const(0)),
                        ],
                        combine="all",
                    ),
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
                    _route_rule(
                        "r_hi_unknown",
                        "高优多输出未知",
                        [
                            {
                                "kind": "group",
                                "combine": "all",
                                "items": [
                                    _compare_item(
                                        _formula_op({**multi_use, "outputs": ["短均"]}, "短均"),
                                        "ge",
                                        _const(0),
                                    ),
                                    _compare_item(
                                        _formula_op({**multi_use, "outputs": ["现"], "inputs": None}, "现"),
                                        "ge",
                                        _const(10),
                                    ),
                                ],
                            }
                        ],
                    ),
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

        exp_calls = [
            c
            for c in scene.market_capability.calls
            if c[0] == "histories" and isinstance(c[1], tuple) and c[1][1].window == expensive_window
        ]
        assert exp_calls == []

        res1 = {r["node_id"]: r for r in s.call("GET", f"runs/{run1_id}/results")["items"]}
        kleene_ports = {p["port_id"]: p["total"] for p in res1["rt_kleene"]["ports"]}
        assert kleene_ports == {"r_u_and_f": 0, "r_f_and_exp": 0, "r_u_or_t": 2, "other": 0, "incomputable": 1}

        tr1 = s.call("GET", f"runs/{run1_id}/member-trace?market=SZ&code=000001")
        kh1 = next(h for h in tr1["hops"] if h["node_id"] == "rt_kleene")
        assert (kh1["port_id"], kh1["stop_reason"]) == ("r_u_or_t", "matched_rule")
        assert kh1["evaluations"][0]["status"] == "not_matched"
        assert [it["status"] for it in kh1["evaluations"][0]["condition"]["items"]] == ["not_computable", "not_matched"]
        assert kh1["evaluations"][1]["status"] == "not_matched"
        assert [it["status"] for it in kh1["evaluations"][1]["condition"]["items"]] == ["not_matched", "not_evaluated"]
        assert kh1["evaluations"][1]["condition"]["items"][1]["measurement"] is None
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

        stop_ports = {p["port_id"]: p["total"] for p in res1["rt_stop"]["ports"]}
        assert stop_ports == {"r_hi_unknown": 1, "r_lo_match": 0, "other": 0, "incomputable": 2}
        sh2 = next(h for h in tr2["hops"] if h["node_id"] == "rt_stop")
        assert (sh2["port_id"], sh2["stop_reason"]) == ("incomputable", "incomputable")
        assert [ev["status"] for ev in sh2["evaluations"]] == ["not_computable", "not_evaluated"]
        assert [it["status"] for it in sh2["evaluations"][0]["condition"]["items"][0]["items"]] == [
            "not_computable",
            "matched",
        ]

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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "live")
    scene.auction_codes = ["000001", "000002", "000003", "000004"]
    orig_source = scene.source
    orig_histories = scene.market_capability.histories

    def source_with_empty(
        strategy_id: str, trading_date: Any, deadline: datetime, observed: Any = ()
    ) -> SourceObservation:
        if strategy_id == "morning_star":
            now = scene.clock.now()
            return SourceObservation("complete", (), received_at=now, available_at=now)
        return orig_source(strategy_id, trading_date, deadline, observed)

    def selective_histories(
        securities: tuple[Security, ...], spec: InputSpec, as_of: datetime, deadline: datetime, *, stop: Any = None
    ) -> dict[Security, History | Problem]:
        out = orig_histories(securities, spec, as_of, deadline, stop=stop)
        for sec in securities:
            if spec.window == 60 and sec.code in ("000002", "000003", "000004"):
                out[sec] = Problem("history_short", "历史不足 60 根", subject=sec)
            elif spec.window == 10 and sec.code == "000004":
                out[sec] = Problem("history_short", "历史不足 10 根", subject=sec)
        return out

    monkeypatch.setattr(scene, "source", source_with_empty)
    monkeypatch.setattr(scene.market_capability, "histories", selective_histories)

    with scene.open() as s:
        palette = s.call("GET", "field-catalog")["node_types"]
        kinds = {item["kind"] for item in palette}
        assert "route" in kinds and "filter" not in kinds

        unit = s.setup_unit("综合汇合单元", 50000)

        def put_formula(fid: str, name: str, expr: str, window: int | None = None) -> dict[str, Any]:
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
                    "window": (window or 120) if req["uses_recursive_window"] else None,
                }
            )
            return _formula_use(fid, ["值"], inputs=inputs)

        ma60_use = put_formula("ma60", "MA60", "MA(C,60)", window=60)
        ma10_use = put_formula("ma10", "MA10", "MA(C,10)", window=10)
        const_use = put_formula("const1", "纯常量", "MA(1,2)", window=2)
        last_use = put_formula("last_p", "现价", "DYNAINFO(7)", window=1)

        wf = s.call("POST", "workflows", {"name": "非法配置与四结局综合验收"})
        wf_path = f"workflows/{wf['workflow_id']}"
        rev0 = wf["revision_id"]

        rank_rule = _route_rule(
            "r_rank",
            "非法名次",
            [_compare_item({"kind": "field", "namespace": "sort", "field": "rank"}, "le", _const(2))],
        )
        illegal_payloads = [
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node("b", trade(unit)),
                ],
                "edges": [edge("e", "s", "start"), edge("s", "b", "data", source_port="bad_port")],
            },
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node("rt", {"kind": "route", "match_mode": "exclusive", "rules": [rank_rule]}),
                ],
                "edges": [edge("e", "s", "start"), edge("s", "rt", "data")],
            },
            {
                "nodes": [
                    node("e", {"kind": "trigger", "name": "e"}),
                    node("s", source("auction_long")),
                    node("t1", {"kind": "take", "count": 5}),
                    node("t2", {"kind": "take", "count": 5}),
                ],
                "edges": [edge("e", "s", "start"), edge("t1", "t2", "data"), edge("t2", "t1", "data")],
            },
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
                            "method": "lexicographic",
                            "terms": [{"value": _formula_op(last_use, "值"), "direction": "descending", "weight": 1}],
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
                        "show_other": True,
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
                edge("rt_main", "u_mixed", "data", source_port="r_hit"),
                edge("rt_normal_002", "u_mixed", "data", source_port="n_002"),
                edge("rt_main", "u_mixed", "data", source_port="r_zero"),
                edge("src_empty", "u_mixed", "data"),
                edge("rt_const", "u_mixed", "data", source_port="c_ok"),
                edge("rt_main", "take_fan1", "data", source_port="r_hit"),
                edge("rt_main", "take_fan2", "data", source_port="r_hit"),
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

        assert s.http.get(f"results/{results['rt_main']['result_id']}/rejected-members").status_code == 404
        assert s.http.get(f"results/{results['rt_main']['result_id']}/members").status_code == 404
        assert s.http.get(f"results/{results['rt_main']['result_id']}/skipped-members").status_code == 404

        assert results["src_empty"]["status"] == "succeeded" and results["src_empty"]["total"] == 0
        assert s.call("GET", f"runs/{run_id}/nodes/rt_main/ports/r_zero")["total"] == 0
        assert results["take_fan1"]["total"] == 1 and results["take_fan2"]["total"] == 1
        ma60_000001_calls = [
            c
            for c in scene.market_capability.calls
            if c[0] == "histories" and isinstance(c[1], tuple) and c[1][0].code == "000001" and c[1][1].window == 60
        ]
        assert len(ma60_000001_calls) == 1

        (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
        intents_by_node: dict[str, list[str]] = {}
        for intent in batch["intents"]:
            intents_by_node.setdefault(intent["node_id"], []).append(intent["position"]["security"]["code"])

        assert results["buy_mixed"]["total"] == 2 and results["buy_mixed"]["skipped_total"] == 2
        assert intents_by_node["buy_mixed"] == ["000001", "000002"]
        for skipped_code in ("000003", "000004"):
            tr = s.call("GET", f"runs/{run_id}/member-trace?market=SZ&code={skipped_code}")
            assert any(h["node_id"] == "buy_mixed" and h["member_kind"] == "skipped" for h in tr["hops"])

        assert results["buy_diff"]["total"] == 0
        assert s.call("GET", f"runs/{run_id}/nodes/diff_unk/ports/out/members")["items"] == []

        assert [
            m["subject"]["code"] for m in s.call("GET", f"runs/{run_id}/nodes/rt_alt/ports/alt_hit/members")["items"]
        ] == ["000003"]
        assert intents_by_node["buy_alt_hit"] == ["000003"]
        assert [
            m["subject"]["code"] for m in s.call("GET", f"runs/{run_id}/nodes/rt_alt/ports/other/members")["items"]
        ] == ["000002"]
        assert intents_by_node["buy_alt_other"] == ["000002"]
        alt_inc = s.call("GET", f"runs/{run_id}/nodes/rt_alt/ports/incomputable/members")["items"]
        assert [m["subject"]["code"] for m in alt_inc] == ["000004"]

        constant_hits = s.call("GET", f"runs/{run_id}/nodes/rt_const/ports/c_ok/members")["items"]
        assert [member["trade_restricted"] for member in constant_hits] == [True, True, True]

        plans = s.call("GET", "plans?status=pending")["items"]
        planned_codes = {p["position"]["security"]["code"] for p in plans}
        assert "000004" not in planned_codes
        assert planned_codes <= {"000001", "000002", "000003"}
        assert "000001" in planned_codes


def test_http_consecutive_first_match_late_old_formula_and_reopen_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(tmp_path / "cond-hist-http")
    sec_a = Security("SZ", "000001", "平安银行")
    pending_once = {"flag": False}
    release_slow = Event()
    entered_slow = Event()

    def observe(strategy_id: str, trading_date: Any, deadline: datetime, observed: Any = ()) -> SourceObservation:
        del trading_date, deadline, observed
        if strategy_id == "morning_star" and pending_once["flag"]:
            pending_once["flag"] = False
            entered_slow.set()
            release_slow.wait(10)
        now = scene.clock.now()
        return SourceObservation(
            "complete", members=(sec_a,), received_at=now, available_at=now, cutoff=None, replace=True
        )

    monkeypatch.setattr(scene, "source", observe)

    with scene.open() as s:
        assert s.http.put(
            "formulas/f_cond",
            json={
                "formula_id": "f_cond",
                "name": "条件信号",
                "text": "值:20;",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
                "archived": False,
            },
        ).is_success
        use = _formula_use("f_cond", ["值"])
        rule = {
            **_route_rule("hit", "连续三次首次", [_compare_item(_formula_op(use, "值"), "ge", _const(10))]),
            "confirmation": {"mode": "consecutive_count", "count": 3, "seconds": 0},
            "pass_mode": "first_match",
        }
        wf = s.call("POST", "workflows", {"name": "连续确认验收"})
        wid = wf["workflow_id"]
        wf_path = f"workflows/{wid}"
        graph = {
            "nodes": [
                node("e_fast", {"kind": "trigger", "name": "快入口", "schedule": {"mode": "manual"}}),
                node("e_slow", {"kind": "trigger", "name": "慢入口", "schedule": {"mode": "manual"}}),
                node("src", source("morning_star")),
                node("rt", {"kind": "route", "match_mode": "exclusive", "rules": [rule]}),
            ],
            "edges": [
                edge("e_fast", "src", "start"),
                edge("e_slow", "src", "start"),
                edge("src", "rt", "data"),
            ],
        }
        rev = s.call("POST", f"{wf_path}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})[
            "revision_id"
        ]
        s.call("POST", f"{wf_path}/resume")

        def trigger_fast() -> list[str]:
            run = s.call("POST", f"{wf_path}/entries/e_fast/runs", {"revision_id": rev})
            s.wait_run(run["run_id"], expected_status="succeeded")
            return [
                m["subject"]["code"] for m in s.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/hit/members")["items"]
            ]

        assert trigger_fast() == []
        assert trigger_fast() == []
        assert trigger_fast() == ["000001"]
        assert trigger_fast() == []

    with scene.open() as s2:

        def trigger_fast_http() -> list[str]:
            run = s2.call("POST", f"{wf_path}/entries/e_fast/runs", {"revision_id": rev})
            s2.wait_run(run["run_id"], expected_status="succeeded")
            return [
                m["subject"]["code"]
                for m in s2.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/hit/members")["items"]
            ]

        assert trigger_fast_http() == []

        assert s2.http.put(
            "formulas/f_cond",
            json={
                "formula_id": "f_cond",
                "name": "条件信号",
                "text": "值:25;",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
                "archived": False,
            },
        ).is_success
        assert trigger_fast_http() == []
        assert trigger_fast_http() == []

    with scene.open() as s3:

        def fast_hits() -> list[str]:
            run = s3.call("POST", f"{wf_path}/entries/e_fast/runs", {"revision_id": rev})
            s3.wait_run(run["run_id"], expected_status="succeeded")
            return [
                m["subject"]["code"]
                for m in s3.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/hit/members")["items"]
            ]

        assert fast_hits() == []
        assert fast_hits() == []
        assert fast_hits() == ["000001"]

        s3.clock.at += timedelta(days=3 if s3.clock.at.weekday() == 4 else 1)
        assert s3.http.put(
            "formulas/f_cond",
            json={
                "formula_id": "f_cond",
                "name": "条件信号",
                "text": "值:0;",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
                "archived": False,
            },
        ).is_success
        pending_once["flag"] = True
        release_slow.clear()
        entered_slow.clear()
        slow_run = s3.call("POST", f"{wf_path}/entries/e_slow/runs", {"revision_id": rev})
        assert entered_slow.wait(5)

        assert s3.http.put(
            "formulas/f_cond",
            json={
                "formula_id": "f_cond",
                "name": "条件信号",
                "text": "值:30;",
                "parameters": [],
                "outputs": [{"name": "值", "kind": "number"}],
                "archived": False,
            },
        ).is_success
        assert fast_hits() == []
        assert fast_hits() == []

        s3.clock.at += timedelta(seconds=1)
        release_slow.set()
        s3.wait_run(slow_run["run_id"], expected_status="succeeded")
        assert s3.call("GET", f"runs/{slow_run['run_id']}/nodes/rt/ports/other/members")["total"] == 1

        assert fast_hits() == ["000001"]


def test_http_per_unit_flat_filtering_and_incomputable_trading_guard(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "per-unit-flat-http")
    scene.window.holdings = (
        position_fact("600001", "SH", "200", "200"),
        position_fact("600002", "SH", "200", "200"),
    )
    with scene.open() as s:
        unit_a = s.setup_unit(
            "单元甲",
            20000,
            lots=[
                {
                    "security": {"market": "SH", "code": "600001"},
                    "shares": 200,
                    "amount": 2000,
                    "fee": 0,
                    "bought": "2026-11-10",
                }
            ],
        )
        unit_b = s.setup_unit(
            "单元乙",
            20000,
            lots=[
                {
                    "security": {"market": "SH", "code": "600002"},
                    "shares": 200,
                    "amount": 2000,
                    "fee": 0,
                    "bought": "2026-11-10",
                }
            ],
        )
        s.call("PUT", f"units/{unit_a}", {"name": "单元甲", "max_holdings": 5})
        s.call("PUT", f"units/{unit_b}", {"name": "单元乙", "max_holdings": 5})

        wf = s.call("POST", "workflows", {"name": "逐单元空仓筛选"})
        wid = wf["workflow_id"]
        wf_path = f"workflows/{wid}"
        flat_rule = _route_rule(
            "flat",
            "空仓",
            [
                _compare_item(
                    {"kind": "field", "namespace": "position", "field": "shares", "unit_scope": "current"},
                    "eq",
                    _const(0),
                )
            ],
        )
        graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}}),
                node(
                    "secs",
                    {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600001", "name": "股票A"},
                            {"market": "SH", "code": "600002", "name": "股票B"},
                            {"market": "SH", "code": "600003", "name": "股票C"},
                        ],
                    },
                ),
                node(
                    "rt",
                    {"kind": "route", "match_mode": "exclusive", "unit_ids": [unit_a, unit_b], "rules": [flat_rule]},
                ),
                node("buy", {**trade([unit_a, unit_b], priority=1), "unit_scope": "inherit", "unit_ids": []}),
            ],
            "edges": [
                edge("entry", "secs", "start"),
                edge("secs", "rt", "data"),
                edge("rt", "buy", "data", source_port="flat"),
            ],
        }
        rev = s.call("POST", f"{wf_path}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})[
            "revision_id"
        ]
        s.call("POST", f"{wf_path}/resume")
        s.call("PUT", f"{wf_path}/entries/entry/authorization", {"environment": "live", "authorized": True})

        run = s.call("POST", f"{wf_path}/entries/entry/runs", {"revision_id": rev})
        s.wait_run(run["run_id"], expected_status="succeeded")
        flat_members = {
            m["subject"]["code"]: sorted(m["unit_ids"])
            for m in s.call("GET", f"runs/{run['run_id']}/nodes/rt/ports/flat/members")["items"]
        }
        assert flat_members == {
            "600001": [unit_b],
            "600002": [unit_a],
            "600003": sorted([unit_a, unit_b]),
        }
        plans = s.call("GET", "plans?status=pending")["items"]
        planned_by_unit: dict[str, set[str]] = {unit_a: set(), unit_b: set()}
        for plan in plans:
            planned_by_unit[plan["position"]["unit_id"]].add(plan["position"]["security"]["code"])
        assert planned_by_unit == {
            unit_a: {"600002", "600003"},
            unit_b: {"600001", "600003"},
        }

        illegal_graph = {
            "nodes": [
                node("entry", {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}}),
                node("secs", {"kind": "securities", "securities": [{"market": "SH", "code": "600001"}]}),
                node(
                    "r1",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_incomputable": True,
                        "rules": [
                            _route_rule(
                                "p1",
                                "现价",
                                [
                                    _compare_item(
                                        {"kind": "field", "namespace": "market", "field": "last"}, "gt", _const(10)
                                    )
                                ],
                            )
                        ],
                    },
                ),
                node(
                    "r_const",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [_route_rule("c1", "纯常量", [_compare_item(_const(1), "eq", _const(1))])],
                    },
                ),
                node("buy", trade(unit_a, priority=1)),
            ],
            "edges": [
                edge("entry", "secs", "start"),
                edge("secs", "r1", "data"),
                edge("r1", "r_const", "data", source_port="incomputable"),
                edge("r_const", "buy", "data", source_port="c1"),
            ],
        }
        resp = s.http.post(f"{wf_path}/inspect", json=illegal_graph)
        assert resp.status_code == 200
        body = resp.json()
        assert body["valid"] is False
        assert any(issue["node_id"] == "buy" for issue in body["issues"])

        legal_graph = {
            **illegal_graph,
            "nodes": [
                *illegal_graph["nodes"][:-2],
                node(
                    "r_const",
                    {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            _route_rule(
                                "c1",
                                "独立行情重判",
                                [
                                    _compare_item(
                                        {"kind": "field", "namespace": "market", "field": "last"}, "gt", _const(5)
                                    )
                                ],
                            )
                        ],
                    },
                ),
                node("buy", trade(unit_a, priority=1)),
            ],
        }
        ok_resp = s.http.post(f"{wf_path}/inspect", json=legal_graph)
        assert ok_resp.status_code == 200 and ok_resp.json()["valid"] is True
