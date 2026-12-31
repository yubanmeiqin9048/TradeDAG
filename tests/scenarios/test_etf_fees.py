from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import BEIJING, BookLevel, Security

from tests.support.terminal_fake import fill_fact, order_fact, position_fact
from tradedag.kernel.errors import FormatError
from tradedag.platform.db import DATABASE_NAME, SCHEMA_VERSION, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

from ._helpers import MatchingScene, create_sim_unit, save_graph, securities_node

SH_ETF = Security("SH", "510300")
SH_STOCK = Security("SH", "600000")

UNIT_CONFIG = {"name": "ETF费用测试单元", "max_holdings": 5, "max_single_position_pct": None}
SIM_UNIT = {**UNIT_CONFIG, "environment": "simulated"}
LIVE_UNIT = {**UNIT_CONFIG, "environment": "live"}
VALID_RULE = {
    "commission_rate": "0.0003",
    "minimum_commission": "5",
    "transfer_fee_rate": "0.00001",
    "stamp_tax_rate": "0.0005",
    "etf_commission_rate": "0.0001",
    "etf_minimum_commission": "0.10",
}


@contextmanager
def _offline_http(path: Path):
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(path, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base},
        ) as http,
    ):
        yield http


def test_schema_version_is_23_and_refuses_v21_untouched(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 25
    db_dir = tmp_path / "wb"
    WorkbenchDatabase.initialize(db_dir, components=ALL_SCHEMA_COMPONENTS)
    with sqlite3.connect(db_dir / DATABASE_NAME) as conn:
        conn.execute("PRAGMA user_version=21")
    with pytest.raises(FormatError, match="版本 21"):
        WorkbenchDatabase.open(db_dir, components=ALL_SCHEMA_COMPONENTS)


def test_fee_rule_validation_defaults_and_persistence_across_reopen(tmp_path: Path) -> None:
    db_dir = tmp_path / "fee_persist"
    with _offline_http(db_dir) as http:
        missing_etf = {
            "commission_rate": "0.00025",
            "minimum_commission": "5",
            "transfer_fee_rate": "0.00001",
            "stamp_tax_rate": "0.0005",
        }
        assert http.put("account/fee-rule", json=missing_etf).status_code == 422
        assert http.put("account/fee-rule", json={**VALID_RULE, "etf_commission_rate": "-0.0001"}).status_code == 422
        assert http.put("account/fee-rule", json={**VALID_RULE, "etf_minimum_commission": "-1"}).status_code == 422

        default_sim = http.post("units", json=SIM_UNIT)
        assert default_sim.is_success, default_sim.text
        default_sim_body = default_sim.json()
        assert default_sim_body["fee_rule"] == {
            "commission_rate": "0.00025",
            "minimum_commission": "5",
            "transfer_fee_rate": "0.00001",
            "stamp_tax_rate": "0.0005",
            "etf_commission_rate": "0.00025",
            "etf_minimum_commission": "5",
        }

        custom_fee = {
            **VALID_RULE,
            "etf_commission_rate": "0.00005",
            "etf_minimum_commission": "0.5",
        }
        custom_sim = http.post("units", json={**SIM_UNIT, "name": "自定义费率虚拟单元", "fee_rule": custom_fee})
        assert custom_sim.is_success, custom_sim.text
        custom_sim_body = custom_sim.json()
        assert custom_sim_body["fee_rule"] == custom_fee

        live_with_fee = http.post("units", json={**LIVE_UNIT, "fee_rule": custom_fee})
        assert live_with_fee.status_code == 422
        assert live_with_fee.json()["code"] == "invalid"

        saved_account = http.put("account/fee-rule", json=VALID_RULE)
        assert saved_account.is_success, saved_account.text
        assert saved_account.json() == VALID_RULE

        edited_fee = {**custom_fee, "etf_minimum_commission": "0"}
        updated_sim = http.put(f"units/{default_sim_body['unit_id']}/fee-rule", json=edited_fee)
        assert updated_sim.is_success, updated_sim.text
        assert updated_sim.json()["fee_rule"] == edited_fee

    with _offline_http(db_dir) as http:
        assert http.get("account/fee-rule").json() == VALID_RULE
        reopened_default = http.get(f"units/{default_sim_body['unit_id']}").json()
        reopened_custom = http.get(f"units/{custom_sim_body['unit_id']}").json()
        assert reopened_default["fee_rule"] == edited_fee
        assert reopened_custom["fee_rule"] == custom_fee
        assert Decimal(reopened_custom["fee_rule"]["etf_commission_rate"]) == Decimal("0.00005")
        assert Decimal(reopened_custom["fee_rule"]["etf_minimum_commission"]) == Decimal("0.5")


def _buy_node(
    unit_ids: list[str],
    *,
    mode: str,
    value: float,
    unit: str,
    confirmation: str = "auto",
) -> dict[str, object]:
    return {
        "kind": "trade",
        "action": "buy",
        "unit_scope": "fixed",
        "unit_ids": unit_ids,
        "sizing": {"mode": mode, "value": {"kind": "constant", "value": value, "unit": unit}},
        "rule": {
            "priority": 1,
            "pricing": {"mode": "value", "value": {"kind": "field", "namespace": "market", "field": "last"}},
            "confirmation": confirmation,
            "shortage_policy": "best_effort",
            "opening_auction": False,
            "closing_auction": False,
            "pre_submit": False,
        },
    }


def _setup_sim_workflow(
    s: MatchingScene,
    name: str,
    nodes: dict[str, dict[str, object]],
    edges: list[tuple[str, str]],
    entries: dict[str, list[str]],
) -> tuple[str, str]:
    wf = s.call("POST", "workflows", {"name": name})
    wid, rev = wf["workflow_id"], wf["revision_id"]
    saved = save_graph(s, wid, rev, nodes, edges, entries)
    rev = saved["revision_id"]
    s.call("POST", f"workflows/{wid}/resume")
    for entry_id in entries:
        s.call("POST", f"workflows/{wid}/entries/{entry_id}/resume")
    s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})
    return wid, rev


def test_mixed_stock_and_etf_budget_planning_partial_fills_and_overview_fee_ratio(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "etf_sim_fees")
    scene.last_price[SH_ETF] = Decimal("2.000")
    scene.lower_limit[SH_ETF] = Decimal("1.800")
    scene.upper_limit[SH_ETF] = Decimal("2.200")
    scene.bids[SH_ETF] = (BookLevel(1, Decimal("1.999"), Decimal(2000)),)
    scene.asks[SH_ETF] = (BookLevel(1, Decimal("2.000"), Decimal(2000)),)
    scene.sequence[SH_ETF] = 0

    scene.last_price[SH_STOCK] = Decimal("10.00")
    scene.lower_limit[SH_STOCK] = Decimal("9.00")
    scene.upper_limit[SH_STOCK] = Decimal("11.00")
    scene.bids[SH_STOCK] = (BookLevel(1, Decimal("9.99"), Decimal(2000)),)
    scene.asks[SH_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(2000)),)
    scene.sequence[SH_STOCK] = 0

    distinct_fee = {
        "commission_rate": "0.001",
        "minimum_commission": "10",
        "transfer_fee_rate": "0.001",
        "stamp_tax_rate": "0.005",
        "etf_commission_rate": "0.0001",
        "etf_minimum_commission": "0.50",
    }

    with scene.open_sim(plugin_available=False) as s:
        budget_unit = s.call(
            "POST",
            "units",
            {
                "name": "预算对比单元",
                "max_holdings": 5,
                "max_single_position_pct": None,
                "environment": "simulated",
                "initial_cash": "100000.00",
                "fee_rule": distinct_fee,
            },
        )
        b_uid = budget_unit["unit_id"]

        wid_b, rev_b = _setup_sim_workflow(
            s,
            "预算换算对比",
            {
                "etf_src": securities_node(SH_ETF),
                "stk_src": securities_node(SH_STOCK),
                "buy_etf": _buy_node([b_uid], mode="fixed_amount", value=2000.5, unit="yuan", confirmation="manual"),
                "buy_stk": _buy_node([b_uid], mode="fixed_amount", value=2012, unit="yuan", confirmation="manual"),
            },
            [("etf_src", "buy_etf"), ("stk_src", "buy_stk")],
            {"entry": ["etf_src", "stk_src"]},
        )
        rid_b = s.run(wid_b, rev_b)
        batch_b = s.call("GET", f"batches?run_id={rid_b}")["items"][0]
        plans_b = {
            p["position"]["security"]["code"]: p
            for p in s.call("GET", f"plans?batch_id={batch_b['batch_id']}")["items"]
        }
        assert plans_b["510300"]["shares"] == 1000
        assert Decimal(plans_b["510300"]["estimated_fee"]) == Decimal("0.50")
        assert plans_b["600000"]["shares"] == 200
        assert Decimal(plans_b["600000"]["estimated_fee"]) == Decimal("12.00")

        partial_fee = {
            "commission_rate": "0.001",
            "minimum_commission": "10",
            "transfer_fee_rate": "0.001",
            "stamp_tax_rate": "0.005",
            "etf_commission_rate": "0.0001",
            "etf_minimum_commission": "1.00",
        }
        trade_unit = s.call(
            "POST",
            "units",
            {
                "name": "分笔结算对比单元",
                "max_holdings": 5,
                "max_single_position_pct": None,
                "environment": "simulated",
                "initial_cash": "100000.00",
                "fee_rule": partial_fee,
            },
        )
        t_uid = trade_unit["unit_id"]

        wid_buy, rev_buy = _setup_sim_workflow(
            s,
            "混排买入分笔",
            {
                "etf_src": securities_node(SH_ETF),
                "stk_src": securities_node(SH_STOCK),
                "buy_etf": _buy_node([t_uid], mode="fixed_shares", value=6000, unit="shares", confirmation="manual"),
                "buy_stk": _buy_node([t_uid], mode="fixed_shares", value=1000, unit="shares", confirmation="manual"),
            },
            [("etf_src", "buy_etf"), ("stk_src", "buy_stk")],
            {"entry": ["etf_src", "stk_src"]},
        )
        rid_buy = s.run(wid_buy, rev_buy)
        buy_batch = s.call("GET", f"batches?run_id={rid_buy}")["items"][0]
        buy_plans = {
            p["position"]["security"]["code"]: p
            for p in s.call("GET", f"plans?batch_id={buy_batch['batch_id']}")["items"]
        }

        def tick(sec: Security, seq: int) -> None:
            s.sequence[sec] = seq
            s.source_time[sec] = s.clock.now() + timedelta(seconds=1)
            s.tick_market(sec)

        etf_buy_oid = s.call("POST", f"plans/{buy_plans['510300']['plan_id']}/confirm")["order_id"]
        stk_buy_oid = s.call("POST", f"plans/{buy_plans['600000']['plan_id']}/confirm")["order_id"]
        tick(SH_ETF, 1)
        tick(SH_STOCK, 1)

        etf_buy_order = s.call("GET", f"orders/{etf_buy_oid}")
        stk_buy_order = s.call("GET", f"orders/{stk_buy_oid}")
        assert etf_buy_order["filled_shares"] == 2000, etf_buy_order
        assert Decimal(etf_buy_order["calculated_fee"]) == Decimal("1.00")
        assert stk_buy_order["filled_shares"] == 1000
        assert Decimal(stk_buy_order["calculated_fee"]) == Decimal("20.00")

        s.asks[SH_ETF] = (BookLevel(1, Decimal("2.000"), Decimal(4000)),)
        tick(SH_ETF, 2)

        etf_buy_done = s.call("GET", f"orders/{etf_buy_oid}")
        assert etf_buy_done["filled_shares"] == 6000
        assert Decimal(etf_buy_done["calculated_fee"]) == Decimal("1.20")
        unit_after_buy = s.call("GET", f"units/{t_uid}")
        assert Decimal(unit_after_buy["cash"]) == Decimal("100000.00") - Decimal("12001.20") - Decimal("10020.00")

        s.bids[SH_ETF] = (BookLevel(1, Decimal("2.000"), Decimal(2000)),)
        s.asks[SH_ETF] = (BookLevel(1, Decimal("2.001"), Decimal(2000)),)
        s.bids[SH_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)
        s.asks[SH_STOCK] = (BookLevel(1, Decimal("10.01"), Decimal(1000)),)

        s.advance(datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING))
        wid_sell, rev_sell = _setup_sim_workflow(
            s,
            "混排卖出分笔",
            {
                "pos": {"kind": "positions", "unit_ids": [t_uid]},
                "sell": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "inherit",
                    "unit_ids": [],
                    "sizing": {"mode": "all", "value": None},
                    "rule": {
                        "priority": 1,
                        "pricing": {
                            "mode": "value",
                            "value": {"kind": "field", "namespace": "market", "field": "last"},
                        },
                        "confirmation": "manual",
                        "shortage_policy": "best_effort",
                        "opening_auction": False,
                        "closing_auction": False,
                        "pre_submit": False,
                    },
                },
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        rid_sell = s.run(wid_sell, rev_sell)
        sell_batch = s.call("GET", f"batches?run_id={rid_sell}")["items"][0]
        sell_plans = {
            p["position"]["security"]["code"]: p
            for p in s.call("GET", f"plans?batch_id={sell_batch['batch_id']}")["items"]
        }
        etf_sell_oid = s.call("POST", f"plans/{sell_plans['510300']['plan_id']}/confirm")["order_id"]
        stk_sell_oid = s.call("POST", f"plans/{sell_plans['600000']['plan_id']}/confirm")["order_id"]
        tick(SH_ETF, 3)
        tick(SH_STOCK, 2)

        etf_sell_order = s.call("GET", f"orders/{etf_sell_oid}")
        stk_sell_order = s.call("GET", f"orders/{stk_sell_oid}")
        assert etf_sell_order["filled_shares"] == 2000
        assert Decimal(etf_sell_order["calculated_fee"]) == Decimal("1.00")
        assert stk_sell_order["filled_shares"] == 1000
        assert Decimal(stk_sell_order["calculated_fee"]) == Decimal("70.00")

        s.bids[SH_ETF] = (BookLevel(1, Decimal("2.000"), Decimal(4000)),)
        tick(SH_ETF, 4)

        etf_sell_done = s.call("GET", f"orders/{etf_sell_oid}")
        assert etf_sell_done["filled_shares"] == 6000
        assert Decimal(etf_sell_done["calculated_fee"]) == Decimal("1.20")
        unit_after_sell = s.call("GET", f"units/{t_uid}")
        expected_final_cash = (
            Decimal("100000.00")
            - Decimal("12001.20")
            - Decimal("10020.00")
            + (Decimal("12000.00") - Decimal("1.20"))
            + (Decimal("10000.00") - Decimal("70.00"))
        )
        assert Decimal(unit_after_sell["cash"]) == expected_final_cash

        ratio_fee = {
            "commission_rate": "0.001",
            "minimum_commission": "10",
            "transfer_fee_rate": "0.001",
            "stamp_tax_rate": "0.005",
            "etf_commission_rate": "0.001",
            "etf_minimum_commission": "1.00",
        }
        etf_only_unit = create_sim_unit(s, "ETF最低佣金占比单元", initial_cash="50000.00", max_holdings=5)
        r_uid = etf_only_unit["unit_id"]
        s.call("PUT", f"units/{r_uid}/fee-rule", ratio_fee)
        s.bids[SH_ETF] = (BookLevel(1, Decimal("1.999"), Decimal(1000)),)
        s.asks[SH_ETF] = (BookLevel(1, Decimal("2.000"), Decimal(1000)),)
        wid_ratio, rev_ratio = _setup_sim_workflow(
            s,
            "ETF最低佣金验证",
            {
                "src": securities_node(SH_ETF),
                "buy": _buy_node([r_uid], mode="fixed_shares", value=1000, unit="shares", confirmation="manual"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rid_ratio = s.run(wid_ratio, rev_ratio)
        ratio_batch = s.call("GET", f"batches?run_id={rid_ratio}")["items"][0]
        ratio_plan = s.call("GET", f"plans?batch_id={ratio_batch['batch_id']}")["items"][0]
        s.call("POST", f"plans/{ratio_plan['plan_id']}/confirm")
        tick(SH_ETF, 5)
        overview = s.call("GET", f"overview?unit_id={r_uid}&range=all")
        assert Decimal(overview["summary"]["min_commission_ratio"]) == Decimal(0)


def test_live_order_and_external_manual_etf_vs_stock_fees(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "etf_live_and_external_fees")
    scene.last_price[SH_ETF] = Decimal("2.000")
    scene.lower_limit[SH_ETF] = Decimal("1.800")
    scene.upper_limit[SH_ETF] = Decimal("2.200")
    scene.last_price[SH_STOCK] = Decimal("10.00")
    scene.lower_limit[SH_STOCK] = Decimal("9.00")
    scene.upper_limit[SH_STOCK] = Decimal("11.00")

    live_fee = {
        "commission_rate": "0.001",
        "minimum_commission": "10",
        "transfer_fee_rate": "0.001",
        "stamp_tax_rate": "0.005",
        "etf_commission_rate": "0.0001",
        "etf_minimum_commission": "1.00",
    }

    scene.window.available_cash = Decimal("50000.00")
    scene.window.contract = "0001"
    scene.window.holdings = (
        position_fact("510300", "SH", 12000, 12000),
        position_fact("600000", "SH", 1000, 1000),
    )

    with scene.open() as s:
        s.call("PUT", "account/fee-rule", live_fee)
        assert s.call("POST", "account/refresh")["complete"]
        unassigned = s.call("GET", "account/unassigned")
        live_unit = s.call(
            "POST",
            "units",
            {"name": "实盘混排费用单元", "max_holdings": 5, "max_single_position_pct": None, "environment": "live"},
        )
        uid = live_unit["unit_id"]
        preview = s.call(
            "POST",
            "allocations",
            {
                "unit_id": uid,
                "account_snapshot_id": unassigned["account_snapshot_id"],
                "cash": "20000.00",
                "lots": [
                    {
                        "security": {"market": "SH", "code": "510300"},
                        "shares": 6000,
                        "bought": "2026-11-19",
                        "amount": "12000.00",
                        "fee": "1.20",
                    },
                ],
            },
        )
        s.call("POST", f"allocations/{preview['allocation_id']}/confirm")

        wf = s.call("POST", "workflows", {"name": "实盘卖出ETF"})
        saved = save_graph(
            s,
            wf["workflow_id"],
            wf["revision_id"],
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "inherit",
                    "unit_ids": [],
                    "sizing": {"mode": "all", "value": None},
                    "rule": {
                        "priority": 1,
                        "pricing": {"mode": "value", "value": {"kind": "constant", "value": 2.0, "unit": "yuan"}},
                        "confirmation": "manual",
                        "shortage_policy": "best_effort",
                        "opening_auction": False,
                        "closing_auction": False,
                        "pre_submit": False,
                    },
                },
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        s.call("POST", f"workflows/{wf['workflow_id']}/resume")
        s.call("POST", f"workflows/{wf['workflow_id']}/entries/entry/resume")
        s.call("PUT", f"workflows/{wf['workflow_id']}/authorization", {"environment": "live", "authorized": True})

        rid = s.run(wf["workflow_id"], saved["revision_id"])
        batch = s.call("GET", f"batches?run_id={rid}")["items"][0]
        plan = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"][0]
        assert Decimal(plan["estimated_fee"]) == Decimal("1.20")

        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        oid = order["order_id"]

        s.window.orders = (
            order_fact(
                "510300",
                "SH",
                "卖出",
                "0001",
                "20261120",
                quantity="6000",
                filled="2000",
                price="2.000",
                status="已报",
                cancelled="0",
                amount="4000.00",
            ),
        )
        s.window.fills = (
            fill_fact(
                "510300",
                "SH",
                "卖出",
                "0001",
                "20261120",
                filled_day="20261120",
                identity="live_f1",
                quantity="2000",
                amount="4000.00",
            ),
        )
        partial = s.call("POST", f"orders/{oid}/query")
        assert partial["filled_shares"] == 2000
        assert Decimal(partial["calculated_fee"]) == Decimal("1.00")

        s.window.orders = (
            order_fact(
                "510300",
                "SH",
                "卖出",
                "0001",
                "20261120",
                quantity="6000",
                filled="6000",
                price="2.000",
                status="已成",
                cancelled="0",
                amount="12000.00",
            ),
        )
        fill_ts = s.clock.now()
        s.window.fills = (
            replace(
                fill_fact(
                    "510300",
                    "SH",
                    "卖出",
                    "0001",
                    "20261120",
                    filled_day="20261120",
                    identity="live_f1",
                    quantity="2000",
                    amount="4000.00",
                ),
                occurred_at=fill_ts,
            ),
            replace(
                fill_fact(
                    "510300",
                    "SH",
                    "卖出",
                    "0001",
                    "20261120",
                    filled_day="20261120",
                    identity="live_f2",
                    quantity="4000",
                    amount="8000.00",
                ),
                occurred_at=fill_ts,
            ),
        )
        done = s.call("POST", f"orders/{oid}/query")
        assert done["filled_shares"] == 6000
        assert done["termination"] == "filled"
        assert Decimal(done["calculated_fee"]) == Decimal("1.20")
        assert Decimal(s.call("GET", f"units/{uid}")["cash"]) == Decimal("31998.80")

        s.window.orders = (
            *s.window.orders,
            order_fact(
                "510300",
                "SH",
                "卖出",
                "9001",
                "20261120",
                quantity="6000",
                filled="6000",
                price="2.000",
                status="已成",
                cancelled="0",
                amount="12000.00",
            ),
            order_fact(
                "600000",
                "SH",
                "卖出",
                "9002",
                "20261120",
                quantity="1000",
                filled="1000",
                price="10.00",
                status="已成",
                cancelled="0",
                amount="10000.00",
            ),
        )
        s.window.fills = (
            *s.window.fills,
            replace(
                fill_fact(
                    "510300",
                    "SH",
                    "卖出",
                    "9001",
                    "20261120",
                    filled_day="20261120",
                    identity="ext_etf_1",
                    quantity="2000",
                    amount="4000.00",
                ),
                occurred_at=fill_ts,
            ),
            replace(
                fill_fact(
                    "510300",
                    "SH",
                    "卖出",
                    "9001",
                    "20261120",
                    filled_day="20261120",
                    identity="ext_etf_2",
                    quantity="4000",
                    amount="8000.00",
                ),
                occurred_at=fill_ts,
            ),
            replace(
                fill_fact(
                    "600000",
                    "SH",
                    "卖出",
                    "9002",
                    "20261120",
                    filled_day="20261120",
                    identity="ext_stk_1",
                    quantity="1000",
                    amount="10000.00",
                ),
                occurred_at=fill_ts,
            ),
        )
        s.window.available_cash = Decimal("83927.60")
        s.window.holdings = ()
        refreshed = s.call("POST", "account/refresh")
        assert refreshed["complete"], refreshed["checks"]
        assert refreshed["cash_sync"] is None or Decimal(refreshed["cash_sync"]["delta"]) == Decimal(0)

        externals = {item["fill_id"]: item for item in s.call("GET", "account/external-trades")["items"]}
        assert Decimal(externals["ext_etf_1"]["allocations"][0]["calculated_fee"]) == Decimal("1.00")
        assert Decimal(externals["ext_etf_1"]["allocations"][0]["cash_delta"]) == Decimal("3999.00")
        assert Decimal(externals["ext_etf_2"]["allocations"][0]["calculated_fee"]) == Decimal("0.20")
        assert Decimal(externals["ext_etf_2"]["allocations"][0]["cash_delta"]) == Decimal("7999.80")
        assert Decimal(externals["ext_stk_1"]["allocations"][0]["calculated_fee"]) == Decimal("70.00")
        assert Decimal(externals["ext_stk_1"]["allocations"][0]["cash_delta"]) == Decimal("9930.00")
