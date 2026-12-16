"""
通过工作台公开 HTTP 接口验证同轮实盘与模拟工作流：
多单元买入、混选持仓身份保持、四象限双授权与未授权预览、跨范围反向交易、故障隔离及重启生命周期。
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import pytest

from contracts.common import PositionKey, Security
from contracts.execution import Fill
from tests.test_trading_journeys import Scene, source

BEIJING = timezone(timedelta(hours=8))


def buy_node(unit_ids: list[str], *, confirmation: str = "manual", priority: int = 1, price: str = "10") -> dict:
    return {
        "kind": "buy",
        "unit_ids": unit_ids,
        "rule": {
            "priority": priority,
            "pricing": {"mode": "fixed", "price": price},
            "confirmation": confirmation,
            "opening_auction": False,
            "closing_auction": False,
            "pre_submit": False,
        },
    }


def sell_node(*, confirmation: str = "manual", priority: int = 1, price: str = "10") -> dict:
    return {
        "kind": "sell",
        "rule": {
            "priority": priority,
            "pricing": {"mode": "fixed", "price": price},
            "confirmation": confirmation,
            "opening_auction": False,
            "closing_auction": False,
            "pre_submit": False,
        },
    }


def _sim_unit(
    scene: Scene, name: str, initial_cash: str = "20000", max_holdings: int = 2, allocation: str = "equal_batch"
) -> dict:
    return scene.call(
        "POST",
        "units",
        {
            "environment": "simulated",
            "name": name,
            "max_holdings": max_holdings,
            "allocation": allocation,
            "initial_cash": initial_cash,
        },
    )


def _save_graph(
    scene: Scene, wid: str, rev: str, nodes: dict, edges: list[tuple[str, str]], entries: dict[str, list[str]]
) -> dict:
    triggers = {eid: {"kind": "trigger", "name": eid, "schedule": {"mode": "manual"}} for eid in entries}
    all_nodes = {**triggers, **nodes}
    payload = {
        "nodes": [{"node_id": nid, "x": 0, "y": 0, "enabled": True, "config": cfg} for nid, cfg in all_nodes.items()],
        "edges": [
            {
                "edge_id": f"{eid}-{root}",
                "source_node_id": eid,
                "source_port_id": "start",
                "target_node_id": root,
                "target_port_id": "start",
                "kind": "start",
            }
            for eid, roots in entries.items()
            for root in roots
        ]
        + [
            {
                "edge_id": f"{src}-{dst}-{idx}",
                "source_node_id": src,
                "source_port_id": "out",
                "target_node_id": dst,
                "target_port_id": "in",
                "kind": "data",
            }
            for idx, (src, dst) in enumerate(edges, 1)
        ],
    }
    return scene.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": payload})


def test_multi_unit_buy_validation_and_dual_authorization_save_copy_lifecycle(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "mixed")
    with scene.open() as s:
        live = s.setup_unit("实盘甲", 20000)
        sim1 = _sim_unit(s, "模拟乙")["unit_id"]
        sim2 = _sim_unit(s, "模拟丙")["unit_id"]
        archived = _sim_unit(s, "已归档")["unit_id"]
        s.call("POST", f"units/{archived}/archive")

        wf = s.call("POST", "workflows", {"name": "混合图"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        assert wf["paused"] is True
        assert wf["live_authorized"] is False
        assert wf["simulated_authorized"] is False

        # 空列表、重复、空白与已归档单元均应被拒绝。
        for bad_ids in ([], [live, live], [""], [live, archived]):
            resp = s.http.post(
                f"workflows/{wid}/validate",
                json={
                    "nodes": [
                        {
                            "node_id": "e1",
                            "x": 0,
                            "y": 0,
                            "enabled": True,
                            "config": {"kind": "trigger", "name": "入口一", "schedule": {"mode": "manual"}},
                        },
                        {"node_id": "src", "x": 0, "y": 0, "enabled": True, "config": source("auction_long")},
                        {"node_id": "buy", "x": 0, "y": 0, "enabled": True, "config": buy_node(bad_ids)},
                    ],
                    "edges": [
                        {
                            "edge_id": "s1",
                            "source_node_id": "e1",
                            "source_port_id": "start",
                            "target_node_id": "src",
                            "target_port_id": "start",
                            "kind": "start",
                        },
                        {
                            "edge_id": "d1",
                            "source_node_id": "src",
                            "source_port_id": "out",
                            "target_node_id": "buy",
                            "target_port_id": "in",
                            "kind": "data",
                        },
                    ],
                },
            )
            assert resp.status_code == 422 or resp.status_code == 400 or resp.json().get("code") == "invalid", (
                bad_ids,
                resp.text,
            )

        # 保存含两个入口且买入节点多选一实两虚的图；新建入口默认暂停且双授权关闭。
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "s1": source("auction_long"),
                "s2": source("morning_star"),
                "b1": buy_node([live, sim1]),
                "b2": buy_node([sim2]),
            },
            [("s1", "b1"), ("s2", "b2")],
            {"entry1": ["s1"], "entry2": ["s2"]},
        )
        rev = saved["revision_id"]
        entries = {e["entry_id"]: e for e in s.call("GET", f"workflows/{wid}/entries")["items"]}
        for entry in entries.values():
            assert entry["paused"] is True
            assert entry["live_authorized"] is False
            assert entry["simulated_authorized"] is False

        # 单独设置入口一实盘授权、整图批量设置模拟授权。
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry1/resume")
        e1 = s.call("PUT", f"workflows/{wid}/entries/entry1/authorization", {"environment": "live", "authorized": True})
        assert e1["live_authorized"] is True and e1["simulated_authorized"] is False
        wf_now = s.call("GET", f"workflows/{wid}")
        assert wf_now["live_authorized"] is False and wf_now["simulated_authorized"] is False

        wf_sim = s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})
        assert wf_sim["live_authorized"] is False and wf_sim["simulated_authorized"] is True
        entries = {e["entry_id"]: e for e in s.call("GET", f"workflows/{wid}/entries")["items"]}
        assert entries["entry1"]["live_authorized"] is True and entries["entry1"]["simulated_authorized"] is True
        assert entries["entry2"]["live_authorized"] is False and entries["entry2"]["simulated_authorized"] is True

        # 保存修改（含更换买入目标单元）保留已有入口启停和两项授权。
        _save_graph(
            s,
            wid,
            rev,
            {
                "s1": source("auction_long"),
                "s2": source("morning_star"),
                "b1": buy_node([live, sim1, sim2]),
                "b2": buy_node([live]),
            },
            [("s1", "b1"), ("s2", "b2")],
            {"entry1": ["s1"], "entry2": ["s2"]},
        )
        entries_after_save = {e["entry_id"]: e for e in s.call("GET", f"workflows/{wid}/entries")["items"]}
        assert entries_after_save["entry1"]["paused"] is False
        assert entries_after_save["entry1"]["live_authorized"] is True
        assert entries_after_save["entry1"]["simulated_authorized"] is True
        assert entries_after_save["entry2"]["paused"] is True
        assert entries_after_save["entry2"]["live_authorized"] is False
        assert entries_after_save["entry2"]["simulated_authorized"] is True

        # 复制工作流：副本暂停、新入口默认暂停且两项授权关闭。
        copied = s.call("POST", f"workflows/{wid}/copy", {"name": "混合图副本"})
        assert copied["paused"] is True
        assert copied["live_authorized"] is False
        assert copied["simulated_authorized"] is False
        for ce in s.call("GET", f"workflows/{copied['workflow_id']}/entries")["items"]:
            assert ce["paused"] is True
            assert ce["live_authorized"] is False
            assert ce["simulated_authorized"] is False


def _seed_sim_holding(
    scene: Scene,
    unit: dict,
    code: str,
    shares: int,
    price: Decimal,
    bought: date,
) -> None:
    """
    通过公开账本合同在模拟单元内记入一笔历史买入成交，用于测试跨日可卖与持仓上下文。
    """
    from typing import Any, cast
    from uuid import uuid4

    from contracts.execution import Plan
    from contracts.ledger import FeeRule
    from contracts.workflows import Pricing, TradeRule

    ledger = cast(Any, scene.http.app).state.ledger
    sec = Security("SZ" if code.startswith(("0", "3")) else "SH", code)
    fee_rule = FeeRule(
        Decimal(unit["fee_rule"]["commission_rate"]),
        Decimal(unit["fee_rule"]["minimum_commission"]),
        Decimal(unit["fee_rule"]["transfer_fee_rate"]),
        Decimal(unit["fee_rule"]["stamp_tax_rate"]),
    )
    amount = price * shares
    fee = ledger.cumulative_fee(fee_rule, "buy", amount)
    p = Plan(
        plan_id=uuid4().hex,
        batch_id=uuid4().hex,
        intent_ids=(uuid4().hex,),
        main_node_id="seed",
        position=PositionKey(unit["unit_id"], sec),
        side="buy",
        limit_price=price,
        shares=shares,
        estimated_fee=fee,
        fee_rule=fee_rule,
        rule=TradeRule(1, Pricing("fixed", price=price)),
        input_ids=(),
        generated_at=datetime.combine(bought, datetime.min.time(), BEIJING),
        deadline=datetime.combine(bought, datetime.max.time(), BEIJING),
        status="submitted",
        reason=None,
        cycle_id=unit["cycle_id"],
        environment="simulated",
    )
    oid = uuid4().hex
    fill = Fill(uuid4().hex, oid, "", bought, shares, amount)
    with ledger.uow.write() as tx:
        ledger.reserve(tx, oid, p, None)
        ledger.apply_fill(tx, p, fill, 0, Decimal(0))


def _wait_orders(scene: Scene, *, expected: int, timeout: float = 5.0) -> list[dict]:
    until = monotonic() + timeout
    while monotonic() < until:
        items = scene.call("GET", "orders")["items"]
        if len(items) >= expected:
            return items
        sleep(0.02)
    return scene.call("GET", "orders")["items"]


@pytest.mark.parametrize(
    ("live_auth", "sim_auth"),
    [(False, False), (False, True), (True, False), (True, True)],
)
def test_four_authorization_combinations_preview_and_zero_terminal_calls_for_simulated(
    tmp_path: Path, live_auth: bool, sim_auth: bool
) -> None:
    scene = Scene(tmp_path / f"auth_{live_auth}_{sim_auth}")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        live = s.setup_unit("实盘主仓", 20000)
        sim1 = _sim_unit(s, "模拟一号", "20000")["unit_id"]
        sim2 = _sim_unit(s, "模拟二号", "50000")["unit_id"]

        wf = s.call("POST", "workflows", {"name": "四组合验证"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy_manual": buy_node([live, sim1], confirmation="manual", priority=1, price="10"),
                "buy_auto": buy_node([sim2], confirmation="auto", priority=2, price="10"),
            },
            [("src", "buy_manual"), ("src", "buy_auto")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "live", "authorized": live_auth})
        s.call(
            "PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "simulated", "authorized": sim_auth}
        )

        with patch.object(s.window, "identity", wraps=s.window.identity) as terminal_id:
            rid = s.run(wid, rev)
            (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
            plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
            assert set(plans) == {live, sim1, sim2}
            assert plans[live]["environment"] == "live"
            assert plans[sim1]["environment"] == "simulated"
            assert plans[sim2]["environment"] == "simulated"

            if not live_auth:
                assert plans[live]["status"] == "preview"
                resp = s.http.post(f"plans/{plans[live]['plan_id']}/confirm")
                assert resp.is_error and resp.json()["code"] == "unauthorized"
                assert s.call("GET", f"plans/{plans[live]['plan_id']}")["status"] == "preview"
            else:
                assert plans[live]["status"] == "pending"

            if not sim_auth:
                assert plans[sim1]["status"] == "preview"
                assert plans[sim2]["status"] == "preview"
                resp = s.http.post(f"plans/{plans[sim1]['plan_id']}/confirm")
                assert resp.is_error and resp.json()["code"] == "unauthorized"
                assert s.call("GET", "orders")["total"] == 0
            else:
                assert plans[sim1]["status"] == "pending"
                # sim2 为自动提交，应在宿主本地提交成功且不触发任何终端调用。
                orders = _wait_orders(s, expected=1)
                assert any(o["plan_id"] == plans[sim2]["plan_id"] and o["environment"] == "simulated" for o in orders)
                sim2_order = next(o for o in orders if o["plan_id"] == plans[sim2]["plan_id"])
                assert sim2_order["acceptance"] == "accepted"
                assert sim2_order["termination"] == "open"
                assert sim2_order["send_state"] == "not_sent"
                assert sim2_order["reconciliation"] == "tracking"
                # 人工确认 sim1 同样零终端调用。
                sim1_order = s.call("POST", f"plans/{plans[sim1]['plan_id']}/confirm")
                assert sim1_order["environment"] == "simulated" and sim1_order["acceptance"] == "accepted"
                # 查询与撤单均走本地，不触发终端；补录实盘证据被拒绝。
                queried = s.call("POST", f"orders/{sim1_order['order_id']}/query")
                assert queried["order_id"] == sim1_order["order_id"]
                bad_ev = s.http.post(
                    f"orders/{sim1_order['order_id']}/evidence",
                    headers={"Idempotency-Key": "sim-ev-1"},
                    json={
                        "evidence_id": "ev1",
                        "order_id": sim1_order["order_id"],
                        "external_order_id": "9999",
                        "observed_at": s.clock.now().isoformat(),
                        "trading_date": "2026-11-20",
                        "source_reference": "人工",
                        "fact": "accepted",
                        "cumulative_shares": 0,
                        "cancelled_shares": None,
                        "fills": [],
                    },
                )
                assert bad_ev.is_error and bad_ev.json()["code"] == "blocked"
                cancelled = s.call("POST", f"orders/{sim1_order['order_id']}/cancel")
                assert cancelled["termination"] == "remainder_cancelled" and cancelled["reconciliation"] == "reconciled"
                assert Decimal(s.call("GET", f"units/{sim1}")["reserved_cash"]) == 0

            # 在模拟路径及实盘确认前，终端零调用。
            terminal_id.assert_not_called()
            assert not s.window.commands

            if live_auth:
                live_order = s.call("POST", f"plans/{plans[live]['plan_id']}/confirm")
                assert live_order["environment"] == "live"
                assert len(s.window.commands) == 1


def test_mixed_positions_preserve_unit_identity_and_opposite_side_scopes(tmp_path: Path) -> None:
    from tests.terminal_fake import position_fact

    scene = Scene(tmp_path / "positions_scope")
    scene.auction_codes = ["000001", "000002"]
    scene.window.holdings = (position_fact("000001", "SZ", 300, 300),)
    with scene.open() as s:
        live1 = s.setup_unit(
            "实盘一",
            10000,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 300,
                    "amount": 2400,  # 成本 8.00，当前价 10.00 -> 收益率 +25%
                    "fee": 0,
                    "bought": "2026-11-18",
                }
            ],
        )
        live2 = s.call(
            "POST", "units", {"environment": "live", "name": "实盘二", "max_holdings": 2, "allocation": "equal_batch"}
        )["unit_id"]
        unassigned = s.call("GET", "account/unassigned")
        aid = s.call(
            "POST",
            "allocations",
            {"unit_id": live2, "cash": "10000", "account_snapshot_id": unassigned["account_snapshot_id"], "lots": []},
        )["allocation_id"]
        s.call("POST", f"allocations/{aid}/confirm")

        sim1 = _sim_unit(s, "模拟一", "20000")
        sim2 = _sim_unit(s, "模拟二", "20000")
        # 模拟一持有 000001 成本 12.00（亏损），模拟二持有 000001 成本 9.00（盈利）
        _seed_sim_holding(s, sim1, "000001", 200, Decimal(12), date(2026, 11, 19))
        _seed_sim_holding(s, sim2, "000001", 400, Decimal(9), date(2026, 11, 17))
        # 模拟一也持有 000002（同股反向测试：模拟一卖 000002，模拟二买 000002）
        _seed_sim_holding(s, sim1, "000002", 200, Decimal(9), date(2026, 11, 19))

        pnl_formula = s.formula("持仓收益率")
        wf = s.call("POST", "workflows", {"name": "混选持仓与反向隔离"})
        wid, rev = wf["workflow_id"], wf["revision_id"]

        # 持仓节点混选 live1、sim1、sim2 -> 条件分流（按收益率分正负）-> 并集汇合（同单元同股去重，跨单元同股保留）
        # -> 排序 -> 截取前 3 项 -> 卖出；同时同入口来源买 live2、sim2（验证同批反向隔离）。
        graph = {
            "nodes": [
                {
                    "node_id": "entry",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "混合入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "pos",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [live1, sim1["unit_id"], sim2["unit_id"]]},
                },
                {
                    "node_id": "route",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "independent",
                        "rules": [
                            {
                                "port_id": "profit",
                                "name": "盈利",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "formula",
                                            "use": pnl_formula,
                                            "comparisons": {
                                                "值": {"operator": "gt", "threshold": {"kind": "constant", "value": 0}}
                                            },
                                            "combine": "all",
                                        }
                                    ],
                                },
                            },
                            {
                                "port_id": "high_profit",
                                "name": "高盈利",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "formula",
                                            "use": pnl_formula,
                                            "comparisons": {
                                                "值": {"operator": "gt", "threshold": {"kind": "constant", "value": 5}}
                                            },
                                            "combine": "all",
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                },
                {"node_id": "merge", "x": 0, "y": 0, "enabled": True, "config": {"kind": "set", "operation": "union"}},
                {
                    "node_id": "sort",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "sort",
                        "method": "single",
                        "terms": [{"use": pnl_formula, "direction": "descending", "weight": 1}],
                    },
                },
                {"node_id": "take", "x": 0, "y": 0, "enabled": True, "config": {"kind": "take", "count": 3}},
                {"node_id": "sell", "x": 0, "y": 0, "enabled": True, "config": sell_node(price="10")},
                {"node_id": "src", "x": 0, "y": 0, "enabled": True, "config": source("auction_long")},
                {
                    "node_id": "buy",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": buy_node([live2, sim2["unit_id"]], price="10"),
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "source_node_id": "entry",
                    "source_port_id": "start",
                    "target_node_id": "pos",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "e2",
                    "source_node_id": "entry",
                    "source_port_id": "start",
                    "target_node_id": "src",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "d1",
                    "source_node_id": "pos",
                    "source_port_id": "out",
                    "target_node_id": "route",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "d2",
                    "source_node_id": "route",
                    "source_port_id": "profit",
                    "target_node_id": "merge",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "d3",
                    "source_node_id": "route",
                    "source_port_id": "high_profit",
                    "target_node_id": "merge",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "d4",
                    "source_node_id": "merge",
                    "source_port_id": "out",
                    "target_node_id": "sort",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "d5",
                    "source_node_id": "sort",
                    "source_port_id": "out",
                    "target_node_id": "take",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "d6",
                    "source_node_id": "take",
                    "source_port_id": "out",
                    "target_node_id": "sell",
                    "target_port_id": "in",
                    "kind": "data",
                },
                {
                    "edge_id": "d7",
                    "source_node_id": "src",
                    "source_port_id": "out",
                    "target_node_id": "buy",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": graph})
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        skips = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        intent_by_id = {i["intent_id"]: i for i in batch["intents"]}

        # 盈利持仓有 3 份（live1-000001、sim2-000001、sim1-000002），sim1-000001 亏损被筛掉；
        # 经两路并集汇合去重后仍为 3 份，各自保留原单元与股数（300、400、200）。
        sell_plans = {
            (p["position"]["unit_id"], p["position"]["security"]["code"]): p for p in plans if p["side"] == "sell"
        }
        assert set(sell_plans) == {
            (live1, "000001"),
            (sim2["unit_id"], "000001"),
            (sim1["unit_id"], "000002"),
        }
        assert sell_plans[live1, "000001"]["shares"] == 300
        assert sell_plans[sim2["unit_id"], "000001"]["shares"] == 400
        assert sell_plans[sim1["unit_id"], "000002"]["shares"] == 200

        # 同批反向隔离：
        # - live2 买 000001 因同属实盘账户且 live1 卖 000001 被跳过；
        # - live2 买 000002 不受 sim1 卖 000002 影响，正常生成实盘买计划！
        # - sim2 买 000002 不受 sim1 卖 000002 影响，正常生成模拟买计划！
        # - sim2 买 000001 因 sim2 自身卖 000001 被跳过！
        buy_plans = {
            (p["position"]["unit_id"], p["position"]["security"]["code"]): p for p in plans if p["side"] == "buy"
        }
        assert set(buy_plans) == {
            (live2, "000002"),
            (sim2["unit_id"], "000002"),
        }
        skipped_pairs = {
            (
                intent_by_id[sk["intent_id"]]["position"]["unit_id"],
                intent_by_id[sk["intent_id"]]["position"]["security"]["code"],
            ): sk["reason"]
            for sk in skips
        }
        assert "同证券卖出" in skipped_pairs[live2, "000001"]
        assert "同证券卖出" in skipped_pairs[sim2["unit_id"], "000001"]


def test_mixed_round_fault_isolation_terminal_funds_reset_and_shared_source(tmp_path: Path) -> None:
    # 1. 终端断开（未加载终端插件）时，模拟单元自动提交仍能正常执行；资金不足仅影响该单元。
    scene = Scene(tmp_path / "faults")
    scene.auction_codes = ["000001"]
    with scene.open(plugin_available=False) as s:
        live = s.call(
            "POST", "units", {"environment": "live", "name": "实盘", "max_holdings": 2, "allocation": "equal_batch"}
        )["unit_id"]
        sim_poor = _sim_unit(s, "模拟缺资", "500")
        sim_ok = _sim_unit(s, "模拟正常", "20000")
        wf = s.call("POST", "workflows", {"name": "无终端故障隔离"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy": buy_node([live, sim_poor["unit_id"], sim_ok["unit_id"]], confirmation="auto", price="10"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        skips = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        intent_by_id = {i["intent_id"]: i for i in batch["intents"]}
        skipped_units = {intent_by_id[sk["intent_id"]]["position"]["unit_id"]: sk["reason"] for sk in skips}
        # sim_poor 资金不足被跳过；live 无账户费用规则或零资金也被跳过；sim_ok 独立成单并本地提交生效。
        assert sim_poor["unit_id"] in skipped_units
        orders = _wait_orders(s, expected=1)
        assert len(orders) == 1
        assert orders[0]["environment"] == "simulated" and orders[0]["acceptance"] == "accepted"

    # 2. 有终端但终端下单断开、模拟缺资、单单元重置与共享来源失败的精准隔离。
    scene2 = Scene(tmp_path / "faults_with_terminal")
    scene2.auction_codes = ["000001"]
    with scene2.open() as s:
        live = s.setup_unit("实盘正常", 20000)
        sim_poor = _sim_unit(s, "模拟缺资", "500")
        sim_reset = _sim_unit(s, "模拟待重置", "20000")
        sim_keep = _sim_unit(s, "模拟保留", "20000")
        _seed_sim_holding(s, sim_keep, "000002", 200, Decimal(9), date(2026, 11, 19))

        wf = s.call("POST", "workflows", {"name": "复合故障隔离"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy": buy_node(
                    [live, sim_poor["unit_id"], sim_reset["unit_id"], sim_keep["unit_id"]],
                    confirmation="manual",
                    price="10",
                ),
                "pos": {"kind": "positions", "unit_ids": [sim_keep["unit_id"]]},
                "sell": sell_node(confirmation="manual", price="10"),
            },
            [("src", "buy"), ("pos", "sell")],
            {"entry": ["src", "pos"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {
            (p["position"]["unit_id"], p["side"]): p
            for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        }
        assert (sim_poor["unit_id"], "buy") not in plans
        assert {
            (live, "buy"),
            (sim_reset["unit_id"], "buy"),
            (sim_keep["unit_id"], "buy"),
            (sim_keep["unit_id"], "sell"),
        } == set(plans)

        # 重置 sim_reset：仅失效 sim_reset 的待确认计划，不影响 live 和 sim_keep。
        s.call(
            "POST", f"units/{sim_reset['unit_id']}/reset", {"cycle_id": sim_reset["cycle_id"], "initial_cash": "30000"}
        )
        assert s.call("GET", f"plans/{plans[sim_reset['unit_id'], 'buy']['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"plans/{plans[live, 'buy']['plan_id']}")["status"] == "pending"
        assert s.call("GET", f"plans/{plans[sim_keep['unit_id'], 'buy']['plan_id']}")["status"] == "pending"

        # 确认 sim_keep 的买入计划：成功且不调用终端。
        sim_order = s.call("POST", f"plans/{plans[sim_keep['unit_id'], 'buy']['plan_id']}/confirm")
        assert sim_order["environment"] == "simulated" and sim_order["acceptance"] == "accepted"
        assert not s.window.commands

        # 共享来源失败：仅阻断依赖来源的买入路径，独立持仓卖出路径仍正常交接。
        s.call("POST", f"plans/{plans[live, 'buy']['plan_id']}/cancel")
        s.call("POST", f"plans/{plans[sim_keep['unit_id'], 'sell']['plan_id']}/cancel")

        orig_source = s.source
        saved_fail = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("morning_star"),
                "buy": buy_node([live, sim_keep["unit_id"]], confirmation="manual", price="10"),
                "pos": {"kind": "positions", "unit_ids": [sim_keep["unit_id"]]},
                "sell": sell_node(confirmation="manual", price="10"),
            },
            [("src", "buy"), ("pos", "sell")],
            {"entry": ["src", "pos"]},
        )
        rev = saved_fail["revision_id"]

        def failing_source(strategy_id, trading_date, deadline, observed=()):
            raise RuntimeError("来源故障")

        s.source = failing_source
        try:
            rid2 = s.run(wid, rev, wait=False)
            s.wait_run(rid2, "partial")
        finally:
            s.source = orig_source
        results = {r["node_id"]: r["status"] for r in s.call("GET", f"runs/{rid2}/results")["items"]}
        assert results["src"] == "read_failed"
        assert results["buy"] == "blocked"
        assert results["pos"] == "succeeded" and results["sell"] == "succeeded"
        (batch2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        plans2 = s.call("GET", f"plans?batch_id={batch2['batch_id']}")["items"]
        assert (
            len(plans2) == 1 and plans2[0]["side"] == "sell" and plans2[0]["position"]["unit_id"] == sim_keep["unit_id"]
        )


def test_dual_authorization_revoke_pause_expire_and_restart_preserve_submitted_orders(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "lifecycle")
    scene.auction_codes = ["000001"]
    with scene.open() as s:
        live = s.setup_unit("实盘", 20000)
        sim1 = _sim_unit(s, "模拟甲", "20000")["unit_id"]
        sim2 = _sim_unit(s, "模拟乙", "20000")["unit_id"]
        wf = s.call("POST", "workflows", {"name": "生命周期验证"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "src": source("auction_long"),
                "buy": buy_node([live, sim1, sim2], confirmation="manual", price="10"),
            },
            [("src", "buy")],
            {"entry": ["src"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "live", "authorized": True})
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        # 轮次 1：撤销实盘授权仅使实盘未提交计划失效，模拟计划不受影响；再次授权不恢复旧计划。
        rid1 = s.run(wid, rev)
        (b1,) = s.call("GET", f"batches?run_id={rid1}")["items"]
        p1 = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={b1['batch_id']}")["items"]}
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "live", "authorized": False})
        assert s.call("GET", f"plans/{p1[live]['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"plans/{p1[sim1]['plan_id']}")["status"] == "pending"
        assert s.call("GET", f"plans/{p1[sim2]['plan_id']}")["status"] == "pending"
        # 重新允许实盘，旧实盘计划仍为 invalid。
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "live", "authorized": True})
        assert s.call("GET", f"plans/{p1[live]['plan_id']}")["status"] == "invalid"
        # 提交 sim1 形成活动模拟委托，然后撤销模拟授权：仅使 sim2 未提交计划失效，不终结已提交 sim1 委托。
        sim1_order = s.call("POST", f"plans/{p1[sim1]['plan_id']}/confirm")
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "simulated", "authorized": False})
        assert s.call("GET", f"plans/{p1[sim2]['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"orders/{sim1_order['order_id']}")["reconciliation"] == "tracking"
        assert s.call("GET", f"orders/{sim1_order['order_id']}")["termination"] == "open"

        # 轮次 2：同时生成实盘与模拟计划；先确认实盘形成已提交委托，再暂停入口使未提交计划失效，已提交委托均不受影响。
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "simulated", "authorized": True})
        rid2 = s.run(wid, rev)
        (b2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        p2 = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={b2['batch_id']}")["items"]}
        # sim1 已有活动委托被跳过，live 和 sim2 生成新计划。
        assert set(p2) == {live, sim2}
        live_order = s.call("POST", f"plans/{p2[live]['plan_id']}/confirm")
        s.call("POST", f"workflows/{wid}/entries/entry/pause")
        assert s.call("GET", f"plans/{p2[sim2]['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"orders/{live_order['order_id']}")["environment"] == "live"
        assert s.call("GET", f"orders/{sim1_order['order_id']}")["reconciliation"] == "tracking"

        # 轮次 3：恢复入口并生成待确认计划，随后推进时间让计划过期；已提交委托仍继续跟踪。
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        rid3 = s.run(wid, rev)
        (b3,) = s.call("GET", f"batches?run_id={rid3}")["items"]
        p3 = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={b3['batch_id']}")["items"]}
        assert sim2 in p3
        s.clock.at += timedelta(seconds=120)
        assert s.call("GET", f"plans/{p3[sim2]['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"orders/{sim1_order['order_id']}")["reconciliation"] == "tracking"

        # 轮次 4：留下一张未提交计划，测试重启保留启停状态、关闭两项授权、失效未提交计划并保留已提交委托。
        rid4 = s.run(wid, rev)
        (b4,) = s.call("GET", f"batches?run_id={rid4}")["items"]
        p4 = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={b4['batch_id']}")["items"]}
        assert p4[sim2]["status"] == "pending"

    with scene.open() as s:
        wf_after = s.call("GET", f"workflows/{wid}")
        (entry_after,) = s.call("GET", f"workflows/{wid}/entries")["items"]
        assert wf_after["paused"] is False
        assert entry_after["paused"] is False
        assert wf_after["live_authorized"] is False
        assert wf_after["simulated_authorized"] is False
        assert entry_after["live_authorized"] is False
        assert entry_after["simulated_authorized"] is False
        assert s.call("GET", f"plans/{p4[sim2]['plan_id']}")["status"] == "invalid"
        # 重启后，已提交的模拟与实盘委托仍保留。
        sim_after = s.call("GET", f"orders/{sim1_order['order_id']}")
        assert sim_after["environment"] == "simulated" and sim_after["reconciliation"] == "tracking"
        live_after = s.call("GET", f"orders/{live_order['order_id']}")
        assert live_after["environment"] == "live"
        # 重启后未重新授权触发新轮次 -> 仅预览，不可提交。
        rid5 = s.run(wid, rev)
        (b5,) = s.call("GET", f"batches?run_id={rid5}")["items"]
        p5 = s.call("GET", f"plans?batch_id={b5['batch_id']}")["items"]
        assert p5 and all(p["status"] == "preview" for p in p5)
