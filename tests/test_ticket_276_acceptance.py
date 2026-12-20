from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from contracts.common import BEIJING
from tests.terminal_fake import fill_fact, order_fact, position_fact
from tests.test_trading_journeys import Scene

DAY = "20261120"


def _node_members(scene: Scene, run_id: str, node_id: str, port_id: str | None = None) -> list[dict]:
    if port_id is not None:
        return scene.call("GET", f"runs/{run_id}/nodes/{node_id}/ports/{port_id}/members")["items"]
    results = scene.call("GET", f"runs/{run_id}/results")["items"]
    res = next(item for item in results if item["node_id"] == node_id)
    return scene.call("GET", f"results/{res['result_id']}/members")["items"]


def _setup_live_and_sim_units(scene: Scene) -> tuple[str, str]:
    fee_rule = {
        "commission_rate": "0.00025",
        "minimum_commission": "5",
        "transfer_fee_rate": "0.00001",
        "stamp_tax_rate": "0.0005",
    }
    scene.call("PUT", "account/fee-rule", fee_rule)
    live_unit = scene.call("POST", "units", {"name": "实盘主单元", "max_holdings": 5, "environment": "live"})["unit_id"]
    sim_unit = scene.call(
        "POST",
        "units",
        {"name": "模拟对照单元", "max_holdings": 5, "environment": "simulated", "initial_cash": "100000"},
    )["unit_id"]
    account = scene.call("POST", "account/refresh")["snapshot"]
    aid = scene.call(
        "POST",
        "allocations",
        {
            "account_snapshot_id": account["account_snapshot_id"],
            "unit_id": live_unit,
            "cash": "50000",
            "lots": [
                {
                    "security": {"market": "SH", "code": "600001", "name": "邯郸钢铁"},
                    "bought": "2026-11-19",
                    "shares": 1000,
                    "amount": "10000",
                    "fee": "5",
                }
            ],
        },
    )["allocation_id"]
    scene.call("POST", f"allocations/{aid}/confirm")
    return live_unit, sim_unit


def test_trading_facts_split_fill_distinct_count_missing_vs_zero_and_reopen_day_start(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb")
    scene.clock.at = datetime(2026, 11, 20, 9, 35, tzinfo=BEIJING)
    scene.window.available_cash = Decimal(100000)
    scene.window.holdings = (position_fact("600001", "SH", 1000, 1000),)

    with scene.open() as s:
        live_unit, sim_unit = _setup_live_and_sim_units(s)

        wf1_id, rev1 = s.graph(
            {
                "sec_a": {"kind": "securities", "securities": [{"market": "SH", "code": "600001"}]},
                "sell_a": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "fixed",
                    "unit_ids": [live_unit],
                    "sizing": {"mode": "fixed_shares", "shares": 300},
                    "rule": {
                        "priority": 0,
                        "pricing": {"mode": "fixed", "price": "10.50"},
                        "confirmation": "manual",
                    },
                },
                "sec_b": {"kind": "securities", "securities": [{"market": "SZ", "code": "000002"}]},
                "buy_b": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [live_unit],
                    "sizing": {"mode": "fixed_shares", "shares": 200},
                    "rule": {
                        "priority": 0,
                        "pricing": {"mode": "fixed", "price": "10.00"},
                        "confirmation": "manual",
                    },
                },
            },
            [("sec_a", "sell_a"), ("sec_b", "buy_b")],
            entries={"t_sell": ["sec_a"], "t_buy": ["sec_b"]},
        )

        # Submit sell order on 600001 and buy order on 000002 at 09:35
        s.run(wf1_id, rev1, entry="t_sell", advance_clock=False)
        s.run(wf1_id, rev1, entry="t_buy", advance_clock=False)
        plans = s.call("GET", "plans?status=pending")["items"]
        sell_plan = next(p for p in plans if p["position"]["security"]["code"] == "600001")
        buy_plan = next(p for p in plans if p["position"]["security"]["code"] == "000002")
        sell_order = s.call("POST", f"plans/{sell_plan['plan_id']}/confirm")
        buy_order = s.call("POST", f"plans/{buy_plan['plan_id']}/confirm")
        sell_contract = sell_order["external_order_id"]
        buy_contract = buy_order["external_order_id"]

        # First partial fill on sell: 100 @ 10.50 at 09:40
        s.clock.at = datetime(2026, 11, 20, 9, 40, tzinfo=BEIJING)
        s.window.orders = (
            order_fact(
                "600001",
                "SH",
                "卖出",
                sell_contract,
                DAY,
                quantity=300,
                filled=100,
                price="10.50",
                status="已报",
                cancelled=0,
                amount="1050",
            ),
            order_fact(
                "000002",
                "SZ",
                "买入",
                buy_contract,
                DAY,
                quantity=200,
                filled=0,
                price="10.00",
                status="已报",
                cancelled=0,
                amount="0",
            ),
        )
        s.window.fills = (
            fill_fact(
                "600001",
                "SH",
                "卖出",
                sell_contract,
                DAY,
                filled_day=DAY,
                identity="f-sell-1",
                quantity=100,
                amount="1050",
            ),
        )
        s.call("POST", f"orders/{sell_order['order_id']}/query")

        # Second partial fill on sell: 100 @ 10.60 + remainder cancelled at 09:42; buy order cancelled with ZERO fills
        s.clock.at = datetime(2026, 11, 20, 9, 42, tzinfo=BEIJING)
        s.window.orders = (
            order_fact(
                "600001",
                "SH",
                "卖出",
                sell_contract,
                DAY,
                quantity=300,
                filled=200,
                price="10.50",
                status="已撤",
                cancelled=100,
                amount="2110",
            ),
            order_fact(
                "000002",
                "SZ",
                "买入",
                buy_contract,
                DAY,
                quantity=200,
                filled=0,
                price="10.00",
                status="已撤",
                cancelled=200,
                amount="0",
            ),
        )
        s.window.fills = (
            fill_fact(
                "600001",
                "SH",
                "卖出",
                sell_contract,
                DAY,
                filled_day=DAY,
                identity="f-sell-1",
                quantity=100,
                amount="1050",
            ),
            fill_fact(
                "600001",
                "SH",
                "卖出",
                sell_contract,
                DAY,
                filled_day=DAY,
                identity="f-sell-2",
                quantity=100,
                amount="1060",
            ),
        )
        s.window.holdings = (position_fact("600001", "SH", 800, 800),)
        s.call("POST", f"orders/{sell_order['order_id']}/query")
        s.call("POST", f"orders/{buy_order['order_id']}/query")

    # Reopen workbench intraday at 10:00 (18 minutes = 1080s after last sell fill at 09:42)
    scene.clock.at = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    with scene.open() as s:
        wf2 = s.call("POST", "workflows", {"name": "交易事实核验"})
        wf2_id = wf2["workflow_id"]
        wf2_graph = {
            "nodes": [
                {
                    "node_id": "t1",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "检查入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "pos1",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [live_unit]},
                },
                {
                    "node_id": "cmp1",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "日初股数",
                                "unit": "shares",
                                "value": {"kind": "field", "namespace": "position", "field": "day_start_shares"},
                            },
                            {
                                "kind": "field",
                                "name": "当前股数",
                                "unit": "shares",
                                "value": {"kind": "field", "namespace": "position", "field": "shares"},
                            },
                            {
                                "kind": "field",
                                "name": "个股市值",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "position", "field": "market_value"},
                            },
                            {
                                "kind": "field",
                                "name": "仓位占比",
                                "unit": "percent",
                                "value": {"kind": "field", "namespace": "position", "field": "position_pct"},
                            },
                            {
                                "kind": "field",
                                "name": "单元总资产",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "unit", "field": "total_assets"},
                            },
                            {
                                "kind": "field",
                                "name": "单元可用资金",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "unit", "field": "available_cash"},
                            },
                            {
                                "kind": "field",
                                "name": "单元持股数",
                                "unit": "number",
                                "value": {"kind": "field", "namespace": "unit", "field": "holding_count"},
                            },
                            {
                                "kind": "field",
                                "name": "剩余名额",
                                "unit": "number",
                                "value": {"kind": "field", "namespace": "unit", "field": "remaining_holding_quota"},
                            },
                            {
                                "kind": "field",
                                "name": "今日卖股数",
                                "unit": "shares",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_sell_shares"},
                            },
                            {
                                "kind": "field",
                                "name": "今日卖金额",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_sell_amount"},
                            },
                            {
                                "kind": "field",
                                "name": "今日卖次数",
                                "unit": "number",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_sell_count"},
                            },
                            {
                                "kind": "field",
                                "name": "今日买次数",
                                "unit": "number",
                                "value": {"kind": "field", "namespace": "trade", "field": "today_buy_count"},
                            },
                            {
                                "kind": "field",
                                "name": "最近卖价",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "trade", "field": "last_sell_price"},
                            },
                            {
                                "kind": "field",
                                "name": "距最近卖秒",
                                "unit": "seconds",
                                "value": {"kind": "field", "namespace": "trade", "field": "last_sell_elapsed_seconds"},
                            },
                            {
                                "kind": "field",
                                "name": "最近买价",
                                "unit": "yuan",
                                "value": {"kind": "field", "namespace": "trade", "field": "last_buy_price"},
                            },
                            {
                                "kind": "field",
                                "name": "模拟日初股数",
                                "unit": "shares",
                                "value": {
                                    "kind": "field",
                                    "namespace": "position",
                                    "field": "day_start_shares",
                                    "unit_scope": "fixed",
                                    "unit_id": sim_unit,
                                },
                            },
                            {
                                "kind": "field",
                                "name": "待回补差额",
                                "unit": "shares",
                                "value": {"kind": "expression", "text": "日初持仓股数 - 持仓股数"},
                            },
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t1",
                    "source_port_id": "start",
                    "target_node_id": "pos1",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "pos1",
                    "source_port_id": "out",
                    "target_node_id": "cmp1",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }

        fields_resp = s.call("POST", f"workflows/{wf2_id}/fields", {"graph": wf2_graph, "node_id": "cmp1"})
        field_keys = {(f["namespace"], f["field"]) for f in fields_resp["fields"]}
        assert ("unit", "total_assets") in field_keys
        assert ("unit", "remaining_holding_quota") in field_keys
        assert ("position", "day_start_shares") in field_keys
        assert ("position", "market_value") in field_keys
        assert ("position", "position_pct") in field_keys
        assert ("trade", "today_sell_count") in field_keys
        assert ("trade", "last_sell_price") in field_keys
        assert ("open_order", "has_inflight_buy") in field_keys

        rev2 = s.call(
            "POST",
            f"workflows/{wf2_id}/revisions",
            {"expected_revision_id": wf2["revision_id"], "graph": wf2_graph},
        )["revision_id"]
        s.call("POST", f"workflows/{wf2_id}/resume")
        run2_id = s.run(wf2_id, rev2, entry="t1", advance_clock=False)

        members = _node_members(s, run2_id, "cmp1")
        assert len(members) == 1
        by_name = {cf["name"]: cf for cf in members[0]["computed_fields"]}
        assert by_name["日初股数"]["value"] == 1000.0
        assert by_name["当前股数"]["value"] == 800.0
        assert by_name["待回补差额"]["value"] == 200.0
        assert by_name["模拟日初股数"]["value"] == 0.0
        assert by_name["单元持股数"]["value"] == 1.0
        assert by_name["剩余名额"]["value"] == 4.0
        assert by_name["个股市值"]["value"] == 8000.0
        assert by_name["单元总资产"]["value"] > 60000.0
        assert abs(by_name["仓位占比"]["value"] - (8000.0 / by_name["单元总资产"]["value"])) < 1e-6
        assert by_name["今日卖股数"]["value"] == 200.0
        assert by_name["今日卖金额"]["value"] == 2110.0
        assert by_name["今日卖次数"]["value"] == 1.0
        assert by_name["今日买次数"]["value"] == 0.0
        assert by_name["最近卖价"]["value"] == 10.6
        assert by_name["距最近卖秒"]["value"] == 1080.0
        assert by_name["最近买价"]["value"] is None
        assert by_name["最近买价"]["problem"] is not None


def test_open_orders_node_cancel_scope_permission_preview_and_cancel_pending_blocking(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb")
    scene.clock.at = datetime(2026, 11, 20, 9, 35, tzinfo=BEIJING)
    scene.window.available_cash = Decimal(100000)
    scene.window.holdings = (position_fact("600001", "SH", 1000, 1000),)

    with scene.open() as s:
        live_unit, _sim_unit = _setup_live_and_sim_units(s)

        nt_by_kind = {item["kind"]: item for item in s.call("GET", "node-types")}
        assert nt_by_kind["open_orders"]["category"] == "fetch"
        assert nt_by_kind["cancel"]["category"] == "action"

        wf1 = s.call("POST", "workflows", {"name": "挂单工作流一"})
        wf1_id = wf1["workflow_id"]
        wf1_graph = {
            "nodes": [
                {
                    "node_id": "t_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "买入入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "sec_b",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SZ", "code": "000002"}]},
                },
                {
                    "node_id": "buy_b",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [live_unit],
                        "sizing": {"mode": "fixed_shares", "shares": 200},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "fixed", "price": "10.00"},
                            "confirmation": "manual",
                        },
                    },
                },
                {
                    "node_id": "t_cancel_wf",
                    "x": 0,
                    "y": 200,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "本图撤单入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "oo_wf",
                    "x": 100,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "open_orders",
                        "unit_ids": [live_unit],
                        "side": "buy",
                        "scope": "current_workflow",
                    },
                },
                {
                    "node_id": "rt_wait",
                    "x": 200,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "r1",
                                "name": "超时未成交",
                                "condition": {
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "open_order",
                                                "field": "wait_seconds",
                                            },
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 30, "unit": "seconds"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "cancel_wf",
                    "x": 300,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "inherit",
                        "side": "buy",
                        "scope": "current_workflow",
                    },
                },
                {
                    "node_id": "t_cancel_all",
                    "x": 0,
                    "y": 400,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "单元撤单入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "oo_all",
                    "x": 100,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "open_orders",
                        "unit_ids": [live_unit],
                        "scope": "unit_managed",
                    },
                },
                {
                    "node_id": "cancel_all",
                    "x": 200,
                    "y": 400,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "inherit",
                        "scope": "unit_managed",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec_b",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "sec_b",
                    "source_port_id": "out",
                    "target_node_id": "buy_b",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "t_cancel_wf",
                    "source_port_id": "start",
                    "target_node_id": "oo_wf",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "oo_wf",
                    "source_port_id": "out",
                    "target_node_id": "rt_wait",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "rt_wait",
                    "source_port_id": "r1",
                    "target_node_id": "cancel_wf",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "t_cancel_all",
                    "source_port_id": "start",
                    "target_node_id": "oo_all",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e7",
                    "source_node_id": "oo_all",
                    "source_port_id": "out",
                    "target_node_id": "cancel_all",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        fields_oo = s.call("POST", f"workflows/{wf1_id}/fields", {"graph": wf1_graph, "node_id": "rt_wait"})["fields"]
        oo_keys = {f["field"] for f in fields_oo if f["namespace"] == "open_order"}
        assert {
            "inflight_buy_shares",
            "inflight_sell_shares",
            "has_inflight_buy",
            "has_inflight_sell",
            "order_price",
            "order_shares",
            "filled_shares",
            "remaining_shares",
            "wait_seconds",
        } <= oo_keys

        rev1 = s.call(
            "POST",
            f"workflows/{wf1_id}/revisions",
            {"expected_revision_id": wf1["revision_id"], "graph": wf1_graph},
        )["revision_id"]
        s.call("POST", f"workflows/{wf1_id}/entries/t_buy/resume")
        s.call("PUT", f"workflows/{wf1_id}/entries/t_buy/authorization", {"environment": "live", "authorized": True})
        s.call("POST", f"workflows/{wf1_id}/entries/t_cancel_wf/resume")
        s.call("POST", f"workflows/{wf1_id}/entries/t_cancel_all/resume")

        wf2_id, rev2 = s.graph(
            {
                "sec_a": {"kind": "securities", "securities": [{"market": "SH", "code": "600001"}]},
                "sell_a": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "fixed",
                    "unit_ids": [live_unit],
                    "sizing": {"mode": "fixed_shares", "shares": 100},
                    "rule": {
                        "priority": 0,
                        "pricing": {"mode": "fixed", "price": "10.50"},
                        "confirmation": "manual",
                    },
                },
            },
            [("sec_a", "sell_a")],
            entries={"t2": ["sec_a"]},
        )

        # Submit both orders; keep both open & unfilled
        s.run(wf1_id, rev1, entry="t_buy", advance_clock=False)
        s.run(wf2_id, rev2, entry="t2", advance_clock=False)
        plans = s.call("GET", "plans?status=pending")["items"]
        p1 = next(p for p in plans if p["position"]["security"]["code"] == "000002")
        p2 = next(p for p in plans if p["position"]["security"]["code"] == "600001")
        ord1 = s.call("POST", f"plans/{p1['plan_id']}/confirm")
        ord2 = s.call("POST", f"plans/{p2['plan_id']}/confirm")
        c1, c2 = ord1["external_order_id"], ord2["external_order_id"]
        s.window.orders = (
            order_fact(
                "000002",
                "SZ",
                "买入",
                c1,
                DAY,
                quantity=200,
                filled=0,
                price="10.00",
                status="已报",
                cancelled=0,
                amount="0",
            ),
            order_fact(
                "600001",
                "SH",
                "卖出",
                c2,
                DAY,
                quantity=100,
                filled=0,
                price="10.50",
                status="已报",
                cancelled=0,
                amount="0",
            ),
        )

        # Advance clock 60s so wait_seconds == 60 >= 30
        s.clock.at += timedelta(seconds=60)
        cancel_cmds_before = [cmd for cmd in s.window.commands if cmd.startswith("cancel")]

        # 1) Permission OFF on t_cancel_wf -> OpenOrdersNode finds unfilled buy order & CancelNode PREVIEWS ONLY
        run_preview = s.run(wf1_id, rev1, entry="t_cancel_wf", advance_clock=False)
        oo_members = _node_members(s, run_preview, "oo_wf")
        assert len(oo_members) == 1
        assert oo_members[0]["subject"]["code"] == "000002"
        oo_detail = oo_members[0]["open_orders"][0]
        assert oo_detail["order_id"] == ord1["order_id"]
        assert oo_detail["source_node_id"] == "buy_b"
        assert oo_detail["order_shares"] == 200
        assert oo_detail["filled_shares"] == 0
        assert oo_detail["remaining_shares"] == 200
        assert oo_detail["wait_seconds"] >= 60.0

        cancel_preview_members = _node_members(s, run_preview, "cancel_wf")
        assert len(cancel_preview_members) == 1
        assert cancel_preview_members[0]["cancel_actions"][0]["outcome"] == "preview"
        assert [cmd for cmd in s.window.commands if cmd.startswith("cancel")] == cancel_cmds_before

        # 2) Turn live permission ON on t_cancel_wf -> submits cancel ONLY for Workflow 1's order
        s.call(
            "PUT",
            f"workflows/{wf1_id}/entries/t_cancel_wf/authorization",
            {"environment": "live", "authorized": True},
        )
        run_cancel = s.run(wf1_id, rev1, entry="t_cancel_wf", advance_clock=False)
        cancel_real_members = _node_members(s, run_cancel, "cancel_wf")
        assert cancel_real_members[0]["cancel_actions"][0]["order_id"] == ord1["order_id"]
        assert cancel_real_members[0]["cancel_actions"][0]["outcome"] == "requested"

        ord1_pending = s.call("GET", f"orders/{ord1['order_id']}")
        assert ord1_pending["cancel_state"] == "requested"
        assert ord1_pending["reconciliation"] == "tracking"
        ord2_untouched = s.call("GET", f"orders/{ord2['order_id']}")
        assert ord2_untouched["cancel_state"] == "none"

        # 3) While cancel-pending, a new buy trigger on (live_unit, 000002) MUST still be BLOCKED by ord1
        run_blocked = s.run(wf1_id, rev1, entry="t_buy", advance_clock=False)
        batches = s.call("GET", f"batches?run_id={run_blocked}")["items"]
        assert len(batches) == 1
        skips = s.call("GET", f"batches/{batches[0]['batch_id']}/skips")["items"]
        assert any(sk["blocking_order_id"] == ord1["order_id"] for sk in skips)

        # 4) Terminal reconciliation with 100 partial fill + remainder_cancelled -> books 100 shares & unblocks
        s.window.orders = (
            order_fact(
                "000002",
                "SZ",
                "买入",
                c1,
                DAY,
                quantity=200,
                filled=100,
                price="10.00",
                status="已撤",
                cancelled=100,
                amount="1000",
            ),
            order_fact(
                "600001",
                "SH",
                "卖出",
                c2,
                DAY,
                quantity=100,
                filled=0,
                price="10.50",
                status="已报",
                cancelled=0,
                amount="0",
            ),
        )
        s.window.fills = (
            fill_fact(
                "000002",
                "SZ",
                "买入",
                c1,
                DAY,
                filled_day=DAY,
                identity="f-b1",
                quantity=100,
                amount="1000",
            ),
        )
        s.window.holdings = (
            position_fact("600001", "SH", 1000, 1000),
            position_fact("000002", "SZ", 100, 0),
        )
        s.call("POST", f"orders/{ord1['order_id']}/query")
        ord1_done = s.call("GET", f"orders/{ord1['order_id']}")
        assert ord1_done["reconciliation"] == "reconciled"
        assert ord1_done["filled_shares"] == 100

        s.run(wf1_id, rev1, entry="t_buy", advance_clock=False)
        new_plans = s.call("GET", "plans?status=pending")["items"]
        assert any(p["position"]["security"]["code"] == "000002" for p in new_plans)

        # 5) Explicit unit_managed scope cancels Workflow 2's open order in live_unit (when permission ON)
        s.call(
            "PUT",
            f"workflows/{wf1_id}/entries/t_cancel_all/authorization",
            {"environment": "live", "authorized": True},
        )
        s.run(wf1_id, rev1, entry="t_cancel_all", advance_clock=False)
        ord2_after = s.call("GET", f"orders/{ord2['order_id']}")
        assert ord2_after["cancel_state"] == "requested"

        # 6) Manual cancel in order management works even when workflow permissions are OFF
        s.call("PUT", f"workflows/{wf2_id}/authorization", {"environment": "live", "authorized": False})
        s.call("POST", f"orders/{ord2['order_id']}/cancel")


def test_simulated_cancel_preview_vs_confirm_and_route_sort_using_trading_facts(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb")
    scene.clock.at = datetime(2026, 11, 20, 9, 35, tzinfo=BEIJING)

    with scene.open() as s:
        sim_unit = s.call(
            "POST",
            "units",
            {"name": "模拟撤单单元", "max_holdings": 3, "environment": "simulated", "initial_cash": "100000"},
        )["unit_id"]

        wf = s.call("POST", "workflows", {"name": "模拟在途排序与撤单"})
        wf_id = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "t_buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "模拟买入入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "x": 100,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600001"},
                            {"market": "SZ", "code": "000002"},
                        ],
                    },
                },
                {
                    "node_id": "rt_unit",
                    "x": 200,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "unit_ids": [sim_unit],
                        "match_mode": "exclusive",
                        "rules": [
                            {
                                "port_id": "ok",
                                "name": "有名额且无在途买单",
                                "condition": {
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "unit",
                                                "field": "remaining_holding_quota",
                                            },
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 1, "unit": "number"},
                                            },
                                        },
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "open_order",
                                                "field": "has_inflight_buy",
                                            },
                                            "comparison": {
                                                "operator": "eq",
                                                "threshold": {"kind": "constant", "value": 0, "unit": "number"},
                                            },
                                        },
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "buy_sim",
                    "x": 300,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "inherit",
                        "sizing": {"mode": "fixed_shares", "shares": 100},
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "fixed", "price": "9.50"},
                            "confirmation": "manual",
                        },
                    },
                },
                {
                    "node_id": "t_cancel",
                    "x": 0,
                    "y": 200,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "模拟撤单入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "oo",
                    "x": 100,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "open_orders",
                        "unit_ids": [sim_unit],
                        "side": "buy",
                        "scope": "current_workflow",
                    },
                },
                {
                    "node_id": "srt",
                    "x": 200,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "sort",
                        "method": "single",
                        "terms": [
                            {
                                "value": {"kind": "field", "namespace": "open_order", "field": "wait_seconds"},
                                "direction": "descending",
                                "weight": 1.0,
                            }
                        ],
                    },
                },
                {
                    "node_id": "cnl",
                    "x": 300,
                    "y": 200,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "inherit",
                        "side": "buy",
                        "scope": "current_workflow",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "t_buy",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "rt_unit",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e3",
                    "source_node_id": "rt_unit",
                    "source_port_id": "ok",
                    "target_node_id": "buy_sim",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e4",
                    "source_node_id": "t_cancel",
                    "source_port_id": "start",
                    "target_node_id": "oo",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e5",
                    "source_node_id": "oo",
                    "source_port_id": "out",
                    "target_node_id": "srt",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "e6",
                    "source_node_id": "srt",
                    "source_port_id": "out",
                    "target_node_id": "cnl",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        rev = s.call(
            "POST",
            f"workflows/{wf_id}/revisions",
            {"expected_revision_id": wf["revision_id"], "graph": graph},
        )["revision_id"]
        s.call("POST", f"workflows/{wf_id}/entries/t_buy/resume")
        s.call(
            "PUT",
            f"workflows/{wf_id}/entries/t_buy/authorization",
            {"environment": "simulated", "authorized": True},
        )
        s.call("POST", f"workflows/{wf_id}/entries/t_cancel/resume")

        # Create 2 pending plans and confirm at different timestamps (t+0s and t+20s)
        s.run(wf_id, rev, entry="t_buy", advance_clock=False)
        plans = s.call("GET", "plans?status=pending")["items"]
        p_a = next(p for p in plans if p["position"]["security"]["code"] == "600001")
        p_b = next(p for p in plans if p["position"]["security"]["code"] == "000002")
        ord_a = s.call("POST", f"plans/{p_a['plan_id']}/confirm")
        s.clock.at += timedelta(seconds=20)
        ord_b = s.call("POST", f"plans/{p_b['plan_id']}/confirm")
        s.clock.at += timedelta(seconds=10)

        # Simulated permission OFF on t_cancel -> preview only, sorted by wait_seconds desc (ord_a waited 30s > ord_b 10s)
        run_prev = s.run(wf_id, rev, entry="t_cancel", advance_clock=False)
        sorted_members = _node_members(s, run_prev, "srt")
        assert [m["subject"]["code"] for m in sorted_members] == ["600001", "000002"]
        cnl_prev = _node_members(s, run_prev, "cnl")
        assert all(m["cancel_actions"][0]["outcome"] == "preview" for m in cnl_prev)
        assert s.call("GET", f"orders/{ord_a['order_id']}")["reconciliation"] == "tracking"
        assert s.call("GET", f"orders/{ord_b['order_id']}")["reconciliation"] == "tracking"

        # RouteNode with has_inflight_buy == 0 filters out BOTH stocks while open!
        run_check = s.run(wf_id, rev, entry="t_buy", advance_clock=False)
        assert _node_members(s, run_check, "rt_unit", "ok") == []

        # Simulated permission ON -> cancels both immediately and reconciles!
        s.call(
            "PUT",
            f"workflows/{wf_id}/entries/t_cancel/authorization",
            {"environment": "simulated", "authorized": True},
        )
        run_real = s.run(wf_id, rev, entry="t_cancel", advance_clock=False)
        cnl_real = _node_members(s, run_real, "cnl")
        assert all(m["cancel_actions"][0]["outcome"] == "confirmed" for m in cnl_real)
        assert s.call("GET", f"orders/{ord_a['order_id']}")["reconciliation"] == "reconciled"
        assert s.call("GET", f"orders/{ord_b['order_id']}")["reconciliation"] == "reconciled"

        # Now has_inflight_buy == 0 passes BOTH stocks again!
        run_after = s.run(wf_id, rev, entry="t_buy", advance_clock=False)
        assert len(_node_members(s, run_after, "rt_unit", "ok")) == 2
