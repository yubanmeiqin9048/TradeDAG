from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from contracts.common import Rejected, Security
from contracts.formulas import (
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConstantValue,
    FieldRefValue,
)
from contracts.workflows import (
    ComputedField,
    ComputeNode,
    Edge,
    Graph,
    Node,
    OpenOrdersNode,
    OrderEventSchedule,
    RouteNode,
    RouteRule,
    TriggerNode,
    UnitRiskEventFacts,
    UnitRiskEventSchedule,
    default_schedule_for_mode,
    is_event_schedule,
    node_ports,
)
from scheduler.fields import collect_available_fields
from scheduler.graph import analyze, unit_ids

BEIJING = timezone(timedelta(hours=8))


def _data_edge(edge_id: str, src: str, dst: str, src_port: str = "out", dst_port: str = "in") -> Edge:
    return Edge(edge_id, src, src_port, dst, dst_port, "data")


def _start_edge(edge_id: str, src: str, dst: str, src_port: str = "start", dst_port: str = "start") -> Edge:
    return Edge(edge_id, src, src_port, dst, dst_port, "start")


def test_unit_risk_event_schedule_contract_ports_and_validation() -> None:
    default_sched = default_schedule_for_mode("unit_risk_event")
    assert isinstance(default_sched, UnitRiskEventSchedule)
    assert default_sched.mode == "unit_risk_event"
    assert default_sched.unit_ids == ()
    assert default_sched.change_kind == "any_tightening"
    assert default_sched.only_when_overweight is False
    assert is_event_schedule(default_sched) is True

    sched = UnitRiskEventSchedule("unit_risk_event", ("u1", "u2"), "cap_lowered", True)
    trg = TriggerNode("trigger", "单元风控收紧", sched)
    ports = node_ports(trg)
    assert [(p.port_id, p.direction, p.edge_kind, p.data_types) for p in ports] == [
        ("out", "out", "data", ("stocks",)),
        ("start", "out", "start", ()),
    ]
    assert unit_ids(trg) == ("u1", "u2")

    empty_graph = Graph(
        (
            Node("t", 0, 0, True, TriggerNode("trigger", "空单元", default_sched)),
            Node("oo", 160, 0, True, OpenOrdersNode("open_orders", ("u1",))),
        ),
        (_start_edge("e1", "t", "oo"),),
    )
    with pytest.raises(Rejected, match="交易单元"):
        analyze(empty_graph)

    dup_graph = Graph(
        (
            Node(
                "t",
                0,
                0,
                True,
                TriggerNode("trigger", "重复单元", UnitRiskEventSchedule("unit_risk_event", ("u1", "u1"))),
            ),
            Node("oo", 160, 0, True, OpenOrdersNode("open_orders", ("u1",))),
        ),
        (_start_edge("e1", "t", "oo"),),
    )
    with pytest.raises(Rejected, match="重复"):
        analyze(dup_graph)

    unconnected_graph = Graph(
        (Node("t", 0, 0, True, trg),),
        (),
    )
    with pytest.raises(Rejected, match="至少需要连接"):
        analyze(unconnected_graph)

    sample_facts = UnitRiskEventFacts(
        unit_id="u1",
        change_kind="cap_lowered",
        previous_trading_mode="allow_all",
        new_trading_mode="allow_all",
        previous_total_position_pct=Decimal("0.8"),
        new_total_position_pct=Decimal("0.5"),
        event_time=datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING),
        current_total_position_pct=Decimal("0.7"),
        overweight_pct=Decimal("0.2"),
        overweight_amount=Decimal(20000),
    )
    assert sample_facts.overweight_amount == Decimal(20000)


def test_unit_risk_event_fields_available_downstream_without_order_event_leak() -> None:
    trg_risk = Node(
        "t_risk",
        0,
        0,
        True,
        TriggerNode("trigger", "风控事件", UnitRiskEventSchedule("unit_risk_event", ("u1",))),
    )
    ctrl_compute = Node(
        "ctrl",
        160,
        0,
        True,
        ComputeNode(
            "compute",
            (
                ComputedField("new_cap", FieldRefValue("event", "new_total_position_pct"), "percent"),
                ComputedField("ow_amt", FieldRefValue("event", "overweight_amount"), "yuan"),
            ),
            flow_mode="control",
        ),
    )
    data_route = Node(
        "rt",
        160,
        120,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "r1",
                    "超仓且收紧",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FieldRefValue("event", "overweight_pct"),
                                Comparison("gt", ConstantValue(0.05, "percent")),
                            ),
                            CompareCondition(
                                FieldRefValue("event", "new_trading_mode"),
                                Comparison("ge", ConstantValue(1)),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    graph = Graph(
        (trg_risk, ctrl_compute, data_route),
        (_start_edge("e1", "t_risk", "ctrl"), _data_edge("e2", "t_risk", "rt")),
    )
    analyze(graph)

    expected_risk_event_fields = {
        ("event", "previous_trading_mode"),
        ("event", "new_trading_mode"),
        ("event", "previous_total_position_pct"),
        ("event", "new_total_position_pct"),
        ("event", "current_total_position_pct"),
        ("event", "overweight_pct"),
        ("event", "overweight_amount"),
    }
    ctrl_fields = {(f.namespace, f.field) for f in collect_available_fields(graph, "ctrl")}
    rt_fields = {(f.namespace, f.field) for f in collect_available_fields(graph, "rt")}
    assert expected_risk_event_fields.issubset(ctrl_fields)
    assert expected_risk_event_fields.issubset(rt_fields)
    assert ("event", "fill_price") not in ctrl_fields
    assert ("event", "fill_price") not in rt_fields

    wrong_graph = Graph(
        (
            Node(
                "t_ord",
                0,
                0,
                True,
                TriggerNode("trigger", "委托事件", OrderEventSchedule("order_event", "each_fill")),
            ),
            Node(
                "bad",
                160,
                0,
                True,
                ComputeNode(
                    "compute",
                    (ComputedField("x", FieldRefValue("event", "overweight_amount"), "yuan"),),
                    flow_mode="control",
                ),
            ),
        ),
        (_start_edge("e1", "t_ord", "bad"),),
    )
    with pytest.raises(Rejected, match="单元风控变化事件"):
        analyze(wrong_graph)


def _wait_until(
    predicate,
    *,
    timeout: float = 10.0,
    message: str = "等待异步状态超时",
    wake=None,
    describe,
) -> None:
    from time import monotonic, sleep

    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        if wake is not None:
            wake()
        sleep(0.02)
    if predicate():
        return
    raise AssertionError(f"{message}；最后状态：{describe()!r}")


def _save_and_enable(s, wid: str, graph: dict, entry_ids: tuple[str, ...], *, sim_auth: bool = True) -> str:
    wf = s.call("GET", f"workflows/{wid}")
    saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})
    for eid in entry_ids:
        s.call("POST", f"workflows/{wid}/entries/{eid}/resume")
        if sim_auth:
            s.call(
                "PUT",
                f"workflows/{wid}/entries/{eid}/authorization",
                {"environment": "simulated", "authorized": True},
            )
    return saved["revision_id"]


def _trigger_and_wait(s, wid: str, entry_id: str, rev_id: str, key: str) -> dict:
    run = s.http.post(
        f"workflows/{wid}/entries/{entry_id}/runs",
        json={"revision_id": rev_id},
        headers={"Idempotency-Key": key},
    )
    assert run.is_success, run.text
    rid = run.json()["run_id"]
    _wait_until(
        lambda: s.call("GET", f"runs/{rid}")["status"] != "running",
        message=f"等待轮次 {rid} 结束超时",
        describe=lambda: s.call("GET", f"runs/{rid}"),
        wake=s.wake_scheduler,
    )
    return s.call("GET", f"runs/{rid}")


def _breadth(now: datetime, up_ratio: Decimal):
    from app.plugin_api import MarketBreadth, Stamp

    return MarketBreadth(
        trading_date=now.astimezone(BEIJING).date(),
        stamp=Stamp("b-live", now, None, now.astimezone(BEIJING).date(), "market"),
        up_count=3500 if up_ratio >= Decimal("0.5") else 1000,
        down_count=1500 if up_ratio >= Decimal("0.5") else 4000,
        flat_count=0,
        up_ratio=up_ratio,
        limit_up_count=80,
        limit_down_count=5,
        broken_limit_count=10,
        seal_rate=Decimal("0.8"),
        highest_board=5,
        total_amount=Decimal(900000000000),
    )


def _node(node_id: str, config: dict, *, name: str = "", x: int = 0, y: int = 0) -> dict:
    return {"node_id": node_id, "name": name, "x": x, "y": y, "enabled": True, "config": config}


def _edge_dict(edge_id: str, src: str, sp: str, dst: str, dp: str, kind: str = "data") -> dict:
    return {
        "edge_id": edge_id,
        "source_node_id": src,
        "source_port_id": sp,
        "target_node_id": dst,
        "target_port_id": dp,
        "kind": kind,
    }


def _seed_holding(s, unit: dict, sec: Security, shares: int, price: Decimal) -> None:
    from dataclasses import replace

    from contracts.execution import Fill
    from tests.test_ledger import plan as make_plan

    ledger = s.http.app.state.ledger
    seeded = replace(
        make_plan(unit["unit_id"], "buy", shares=shares, fee="0", stock=sec),
        plan_id=f"seed-plan-{sec.code}",
        limit_price=price,
        generated_at=s.clock.now() - timedelta(days=1),
        deadline=s.clock.now() + timedelta(hours=1),
        environment="simulated",
        cycle_id=unit["cycle_id"],
    )
    fill = Fill(
        fill_id=f"seed-fill-{sec.code}",
        order_id=f"seed-order-{sec.code}",
        external_order_id="",
        trading_date=(s.clock.now() - timedelta(days=1)).astimezone(BEIJING).date(),
        shares=shares,
        amount=price * Decimal(shares),
    )
    with ledger.uow.write() as tx:
        ledger.reserve(tx, fill.order_id, seeded, None)
        ledger.apply_fill(tx, seeded, fill, 0, Decimal(0))


def test_unit_risk_event_tightening_filters_masked_sources_and_overweight_gate(tmp_path) -> None:
    from tests.test_trading_journeys import Scene

    sec = Security("SZ", "000001", "平安银行")
    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        unit = s.call(
            "POST",
            "units",
            {
                "name": "风控事件测试单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        _seed_holding(s, unit, sec, 5000, Decimal(10))

        wf_evt = s.call("POST", "workflows", {"name": "监听入口组"})
        wid_evt = wf_evt["workflow_id"]
        graph_evt = {
            "nodes": [
                _node(
                    "e_mode",
                    {
                        "kind": "trigger",
                        "name": "仅模式变严",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "mode_tightened",
                            "only_when_overweight": False,
                        },
                    },
                ),
                _node(
                    "e_cap_ow",
                    {
                        "kind": "trigger",
                        "name": "上限下调且超仓",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "cap_lowered",
                            "only_when_overweight": True,
                        },
                    },
                ),
                _node("tk_m", {"kind": "take", "count": 10}, x=180),
                _node("tk_c", {"kind": "take", "count": 10}, x=180, y=120),
            ],
            "edges": [
                _edge_dict("em", "e_mode", "out", "tk_m", "in"),
                _edge_dict("ec", "e_cap_ow", "out", "tk_c", "in"),
            ],
        }
        _save_and_enable(s, wid_evt, graph_evt, ("e_mode", "e_cap_ow"))

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.60", "locked_today": False},
        )
        s.wake_scheduler()
        _wait_until(
            lambda: len(s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"]) == 1,
            wake=s.wake_scheduler,
            describe=lambda: s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"],
        )
        assert s.call("GET", f"workflows/{wid_evt}/entries/e_mode/events")["items"] == []
        cap_ev1 = s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"][0]
        assert cap_ev1["status"] == "expired"
        assert "未超仓" in (cap_ev1["reason"] or "")

        s.call("DELETE", f"units/{uid}/risk/override")
        s.wake_scheduler()
        assert s.call("GET", f"workflows/{wid_evt}/entries/e_mode/events")["items"] == []
        assert len(s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"]) == 1

        s.clock.at += timedelta(seconds=1)
        s.call(
            "PUT", f"units/{uid}/risk", {"trading_mode": "paused", "total_position_pct": "0.30", "locked_today": True}
        )
        _wait_until(
            lambda: (
                s.call("GET", f"workflows/{wid_evt}/entries/e_mode/events")["items"]
                and s.call("GET", f"workflows/{wid_evt}/entries/e_mode/events")["items"][0]["status"] == "dispatched"
                and s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"][0]["status"] == "dispatched"
            ),
            describe=lambda: [
                s.call("GET", f"workflows/{wid_evt}/entries/{eid}/events") for eid in ("e_mode", "e_cap_ow")
            ],
            wake=s.wake_scheduler,
        )
        ev_cap = s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"][0]
        ur_facts = ev_cap["unit_risk_event"]
        actual_cash = Decimal(s.call("GET", f"units/{uid}")["cash"])
        total_assets = actual_cash + Decimal(50000)
        expected_cur = (Decimal(50000) / total_assets).quantize(Decimal("0.000001"))
        expected_ow_pct = expected_cur - Decimal("0.3")
        expected_ow_amt = (Decimal(50000) - total_assets * Decimal("0.3")).quantize(Decimal("0.01"))
        assert ur_facts["previous_trading_mode"] == "allow_all"
        assert ur_facts["new_trading_mode"] == "paused"
        assert Decimal(ur_facts["previous_total_position_pct"]) == Decimal(1)
        assert Decimal(ur_facts["new_total_position_pct"]) == Decimal("0.3")
        assert Decimal(ur_facts["current_total_position_pct"]) == expected_cur
        assert Decimal(ur_facts["overweight_pct"]) == expected_ow_pct
        assert Decimal(ur_facts["overweight_amount"]) == expected_ow_amt

        wf_masked = s.call("POST", "workflows", {"name": "被遮蔽来源"})
        wid_masked = wf_masked["workflow_id"]
        graph_masked = {
            "nodes": [
                _node("tm", {"kind": "trigger", "name": "写弱约束", "schedule": {"mode": "manual"}}),
                _node(
                    "ur",
                    {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "reduce_only",
                        "total_position_pct": {"kind": "constant", "value": 0.4, "unit": "percent"},
                    },
                    x=160,
                ),
            ],
            "edges": [_edge_dict("e1", "tm", "start", "ur", "start", "start")],
        }
        rev_masked = _save_and_enable(s, wid_masked, graph_masked, ("tm",))
        _trigger_and_wait(s, wid_masked, "tm", rev_masked, "masked-1")
        s.wake_scheduler()
        assert len(s.call("GET", f"workflows/{wid_evt}/entries/e_mode/events")["items"]) == 1
        assert len(s.call("GET", f"workflows/{wid_evt}/entries/e_cap_ow/events")["items"]) == 2


def test_unit_risk_event_missing_valuation_skips_when_only_overweight(tmp_path, monkeypatch) -> None:
    from contracts.common import Problem
    from tests.test_trading_journeys import Scene

    sec = Security("SZ", "000002", "万科A")
    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        unit = s.call(
            "POST",
            "units",
            {
                "name": "缺估值单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        _seed_holding(s, unit, sec, 1000, Decimal(10))
        monkeypatch.setattr(
            s.market_capability,
            "quote_many",
            lambda secs, deadline, *, fields, stop=None: {item: Problem("missing_input", "暂无报价") for item in secs},
        )

        wf_evt = s.call("POST", "workflows", {"name": "缺估值监听"})
        wid_evt = wf_evt["workflow_id"]
        graph_evt = {
            "nodes": [
                _node(
                    "e_ow",
                    {
                        "kind": "trigger",
                        "name": "仅超仓",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "cap_lowered",
                            "only_when_overweight": True,
                        },
                    },
                ),
                _node("tk", {"kind": "take", "count": 5}, x=180),
            ],
            "edges": [_edge_dict("e1", "e_ow", "out", "tk", "in")],
        }
        _save_and_enable(s, wid_evt, graph_evt, ("e_ow",))
        s.call("PUT", f"units/{uid}/risk", {"total_position_pct": "0.50", "locked_today": False})
        _wait_until(
            lambda: any(
                item["status"] == "expired"
                for item in s.call("GET", f"workflows/{wid_evt}/entries/e_ow/events")["items"]
            ),
            describe=lambda: s.call("GET", f"workflows/{wid_evt}/entries/e_ow/events"),
            wake=s.wake_scheduler,
        )
        ev = s.call("GET", f"workflows/{wid_evt}/entries/e_ow/events")["items"][0]
        assert ev["status"] == "expired"
        assert "估值" in (ev["reason"] or "")


def test_unit_risk_event_anti_loop_blocks_cyclic_entry_chain(tmp_path) -> None:
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        unit = s.call(
            "POST",
            "units",
            {
                "name": "防循环单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]

        wf = s.call("POST", "workflows", {"name": "防循环测试"})
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                _node(
                    "e_loop",
                    {
                        "kind": "trigger",
                        "name": "风控自循环入口",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "any_tightening",
                            "only_when_overweight": False,
                        },
                    },
                ),
                _node(
                    "ur_again",
                    {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "paused",
                        "total_position_pct": {"kind": "constant", "value": 0.2, "unit": "percent"},
                    },
                    x=200,
                ),
            ],
            "edges": [_edge_dict("e1", "e_loop", "start", "ur_again", "start", "start")],
        }
        _save_and_enable(s, wid, graph, ("e_loop",))

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.50", "locked_today": False},
        )
        _wait_until(
            lambda: any(
                e["status"] == "loop_blocked" for e in s.call("GET", f"workflows/{wid}/entries/e_loop/events")["items"]
            ),
            describe=lambda: s.call("GET", f"workflows/{wid}/entries/e_loop/events"),
            wake=s.wake_scheduler,
        )
        events = s.call("GET", f"workflows/{wid}/entries/e_loop/events")["items"]
        blocked = [e for e in events if e["status"] == "loop_blocked"]
        assert len(blocked) == 1
        assert f"{wid}:e_loop" in blocked[0]["chain_path"]
        assert "防循环" in (blocked[0]["reason"] or "")


def test_e2e_breadth_timing_tightens_invalidates_plans_rebalances_cancels_and_recovers(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    from tests.test_trading_journeys import Scene

    sec_held = Security("SZ", "000001", "平安银行")
    sec_open = Security("SZ", "000002", "万科A")
    sec_pending = Security("SH", "600000", "浦发银行")
    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        orig_quote = s.market_capability.quote
        monkeypatch.setattr(
            s.market_capability,
            "quote",
            lambda sec, dl, *, stop=None: replace(
                orig_quote(sec, dl, stop=stop), last=Decimal(10), previous_close=Decimal(10)
            ),
        )
        unit = s.call(
            "POST",
            "units",
            {
                "name": "择时闭环单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        _seed_holding(s, unit, sec_held, 6000, Decimal(10))

        wf_open = s.call("POST", "workflows", {"name": "挂单买流"})
        wid_open = wf_open["workflow_id"]
        g_open = {
            "nodes": [
                _node("t_o", {"kind": "trigger", "name": "买挂单", "schedule": {"mode": "manual"}}),
                _node(
                    "s_o",
                    {"kind": "securities", "securities": [{"market": sec_open.market, "code": sec_open.code}]},
                    x=160,
                ),
                _node(
                    "b_o",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "fixed", "price": "9.00"},
                            "confirmation": "auto",
                        },
                    },
                    x=320,
                ),
            ],
            "edges": [
                _edge_dict("e1", "t_o", "start", "s_o", "start", "start"),
                _edge_dict("e2", "s_o", "out", "b_o", "in"),
            ],
        }
        rev_open = _save_and_enable(s, wid_open, g_open, ("t_o",))
        _trigger_and_wait(s, wid_open, "t_o", rev_open, "open-buy-1")
        _wait_until(
            lambda: s.call("GET", "orders")["total"] == 1,
            wake=s.wake_scheduler,
            describe=lambda: s.call("GET", "orders"),
        )
        open_order_id = s.call("GET", "orders")["items"][0]["order_id"]

        wf_pend = s.call("POST", "workflows", {"name": "待确认买流"})
        wid_pend = wf_pend["workflow_id"]
        g_pend = {
            "nodes": [
                _node("t_p", {"kind": "trigger", "name": "待确认", "schedule": {"mode": "manual"}}),
                _node(
                    "s_p",
                    {"kind": "securities", "securities": [{"market": sec_pending.market, "code": sec_pending.code}]},
                    x=160,
                ),
                _node(
                    "b_p",
                    {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "fixed", "price": "9.50"},
                            "confirmation": "manual",
                        },
                    },
                    x=320,
                ),
            ],
            "edges": [
                _edge_dict("e1", "t_p", "start", "s_p", "start", "start"),
                _edge_dict("e2", "s_p", "out", "b_p", "in"),
            ],
        }
        rev_pend = _save_and_enable(s, wid_pend, g_pend, ("t_p",))
        _trigger_and_wait(s, wid_pend, "t_p", rev_pend, "pend-buy-1")
        pending_plan_id = s.call("GET", "plans?status=pending")["items"][0]["plan_id"]

        wf_resp = s.call("POST", "workflows", {"name": "风控响应降仓撤单流"})
        wid_resp = wf_resp["workflow_id"]
        g_resp = {
            "nodes": [
                _node(
                    "e_risk",
                    {
                        "kind": "trigger",
                        "name": "收紧响应",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "any_tightening",
                            "only_when_overweight": True,
                        },
                    },
                ),
                _node(
                    "reb",
                    {
                        "kind": "trade",
                        "action": "rebalance",
                        "unit_scope": "inherit",
                        "sizing": {
                            "mode": "target_weight_pct",
                            "value": {
                                "kind": "expression",
                                "text": "持仓占比 * 新总仓位上限 / 事件当前总仓位",
                            },
                            "direction": "sell_only",
                        },
                        "rule": {
                            "priority": 0,
                            "pricing": {"mode": "fixed", "price": "10.00"},
                            "confirmation": "manual",
                        },
                    },
                    x=220,
                    y=0,
                ),
                _node(
                    "oo",
                    {
                        "kind": "open_orders",
                        "unit_ids": [uid],
                        "side": "buy",
                        "scope": "unit_managed",
                    },
                    x=220,
                    y=160,
                ),
                _node(
                    "cnl",
                    {
                        "kind": "cancel",
                        "unit_scope": "inherit",
                        "side": "buy",
                        "scope": "unit_managed",
                    },
                    x=440,
                    y=160,
                ),
            ],
            "edges": [
                _edge_dict("er1", "e_risk", "out", "reb", "in"),
                _edge_dict("er2", "e_risk", "start", "oo", "start", "start"),
                _edge_dict("er3", "oo", "out", "cnl", "in"),
            ],
        }
        _save_and_enable(s, wid_resp, g_resp, ("e_risk",))

        wf_timing = s.call("POST", "workflows", {"name": "市场广度择时流"})
        wid_timing = wf_timing["workflow_id"]
        g_timing = {
            "nodes": [
                _node("t_tm", {"kind": "trigger", "name": "择时", "schedule": {"mode": "manual"}}),
                _node(
                    "rt_tm",
                    {
                        "kind": "route",
                        "flow_mode": "control",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "rules": [
                            {
                                "port_id": "weak",
                                "name": "弱市防守",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market_breadth",
                                                "field": "up_ratio",
                                            },
                                            "comparison": {
                                                "operator": "lt",
                                                "threshold": {"kind": "constant", "value": 0.4, "unit": "percent"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                    x=180,
                ),
                _node(
                    "ur_def",
                    {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "reduce_only",
                        "total_position_pct": {"kind": "constant", "value": 0.3, "unit": "percent"},
                        "label": "弱市降仓",
                    },
                    x=380,
                    y=-60,
                ),
                _node(
                    "ur_open",
                    {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "allow_all",
                        "total_position_pct": {"kind": "constant", "value": 1.0, "unit": "percent"},
                        "label": "强市恢复",
                    },
                    x=380,
                    y=80,
                ),
            ],
            "edges": [
                _edge_dict("et1", "t_tm", "start", "rt_tm", "start", "start"),
                _edge_dict("et2", "rt_tm", "weak", "ur_def", "start", "start"),
                _edge_dict("et3", "rt_tm", "other", "ur_open", "start", "start"),
            ],
        }
        rev_timing = _save_and_enable(s, wid_timing, g_timing, ("t_tm",))

        s.market_capability.breadth_live = _breadth(s.clock.now(), Decimal("0.2"))
        _trigger_and_wait(s, wid_timing, "t_tm", rev_timing, "timing-weak")
        assert s.call("GET", f"plans/{pending_plan_id}")["status"] == "invalid"

        _wait_until(
            lambda: any(
                e["status"] == "dispatched" and e["run_id"]
                for e in s.call("GET", f"workflows/{wid_resp}/entries/e_risk/events")["items"]
            ),
            describe=lambda: s.call("GET", f"workflows/{wid_resp}/entries/e_risk/events"),
            wake=s.wake_scheduler,
        )
        resp_ev = s.call("GET", f"workflows/{wid_resp}/entries/e_risk/events")["items"][0]
        resp_run_id = resp_ev["run_id"]
        _wait_until(
            lambda: s.call("GET", f"runs/{resp_run_id}")["status"] != "running",
            describe=lambda: s.call("GET", f"runs/{resp_run_id}"),
            wake=s.wake_scheduler,
        )

        pending_after = s.call("GET", "plans?status=pending")["items"]
        sell_plans = [p for p in pending_after if p["side"] == "sell" and p["position"]["security"]["code"] == "000001"]
        assert len(sell_plans) == 1
        assert sell_plans[0]["shares"] == 3000

        cnl_order = s.call("GET", f"orders/{open_order_id}")
        assert cnl_order["cancel_state"] in ("requested", "confirmed")

        trace = s.call("GET", f"runs/{resp_run_id}/member-trace?market=SZ&code=000001")
        assert any(hop["unit_risk_event"] is not None for hop in trace["hops"])
        resp_run = s.call("GET", f"runs/{resp_run_id}")
        assert resp_run["event_id"] == resp_ev["event_id"]
        assert len(resp_run["chain_path"]) >= 2

        s.call("POST", f"plans/{sell_plans[0]['plan_id']}/cancel")
        samples_resp = s.call("GET", f"workflows/{wid_resp}/entries/e_risk/event-samples")
        assert samples_resp["event_type"] == "unit_risk_event"
        assert len(samples_resp["samples"]) >= 1
        dry_real = s.call(
            "POST",
            f"workflows/{wid_resp}/dry-run",
            {
                "source_kind": "revision",
                "session_id": "sess-ur-evt-real",
                "entry_id": "e_risk",
                "graph": g_resp,
                "event_sample": {"manual": False, "sample_id": samples_resp["samples"][0]["sample_id"]},
            },
        )
        assert dry_real["reports"][0]["status"] == "succeeded"
        assert len(dry_real["reports"][0]["preview_plans"]) == 1
        assert dry_real["reports"][0]["preview_plans"][0]["shares"] == 3000

        actual_cur_pct = resp_ev["unit_risk_event"]["current_total_position_pct"]
        dry_manual = s.call(
            "POST",
            f"workflows/{wid_resp}/dry-run",
            {
                "source_kind": "draft",
                "session_id": "sess-ur-evt-manual",
                "entry_id": "e_risk",
                "graph": g_resp,
                "event_sample": {
                    "manual": True,
                    "sample_id": "manual",
                    "unit_risk_event": {
                        "unit_id": uid,
                        "change_kind": "cap_lowered",
                        "previous_trading_mode": "allow_all",
                        "new_trading_mode": "reduce_only",
                        "previous_total_position_pct": "1",
                        "new_total_position_pct": "0.2",
                        "current_total_position_pct": actual_cur_pct,
                        "overweight_pct": str(Decimal(actual_cur_pct) - Decimal("0.2")),
                        "overweight_amount": "40000",
                        "event_time": s.clock.now().isoformat(),
                    },
                },
            },
        )
        assert dry_manual["reports"][0]["event_sample_manual"] is True
        assert dry_manual["reports"][0]["preview_plans"][0]["shares"] == 4000

        s.clock.at += timedelta(seconds=10)
        s.market_capability.breadth_live = _breadth(s.clock.now(), Decimal("0.75"))
        _trigger_and_wait(s, wid_timing, "t_tm", rev_timing, "timing-recover")
        recovered_unit = s.call("GET", f"units/{uid}")
        assert recovered_unit["effective_trading_mode"] == "allow_all"
        assert Decimal(recovered_unit["effective_total_position_pct"]) == Decimal(1)
        assert len(s.call("GET", f"workflows/{wid_resp}/entries/e_risk/events")["items"]) == 1

        _trigger_and_wait(s, wid_pend, "t_p", rev_pend, "pend-buy-after-recover")
        reopened_buys = [
            p
            for p in s.call("GET", "plans?status=pending")["items"]
            if p["side"] == "buy" and p["position"]["security"]["code"] == "600000"
        ]
        assert len(reopened_buys) == 1


def _risk_unit(scene, name: str, *, default_mode: str = "allow_all") -> dict:
    return scene.call(
        "POST",
        "units",
        {
            "name": name,
            "environment": "simulated",
            "max_holdings": 5,
            "default_trading_mode": default_mode,
            "initial_cash": "100000",
        },
    )


def _risk_listener(scene, unit_ids: list[str], *, overweight: bool = False) -> str:
    workflow_id, _ = scene.graph(
        {
            "entry": {
                "kind": "trigger",
                "name": "监听收紧",
                "schedule": {
                    "mode": "unit_risk_event",
                    "unit_ids": unit_ids,
                    "change_kind": "any_tightening",
                    "only_when_overweight": overweight,
                },
            },
            "take": {"kind": "take", "count": 5},
        },
        [("entry", "take")],
        entries={"entry": []},
    )
    return f"workflows/{workflow_id}/entries/entry/events"


def test_rollover_and_reset_each_tighten_once_and_reset_waits_for_manual_release(tmp_path) -> None:
    from tests.test_trading_journeys import Scene, trade

    with Scene(tmp_path).open() as scene:
        scene.advance(datetime(2026, 12, 23, 10, tzinfo=BEIJING))
        unit = _risk_unit(scene, "默拒单元", default_mode="reduce_only")
        uid = unit["unit_id"]
        events = _risk_listener(scene, [uid])
        scene.call("PUT", f"units/{uid}/risk", {"trading_mode": "allow_all"})
        workflow = scene.graph(
            {"sec": {"kind": "securities", "securities": [{"market": "SH", "code": "600001"}]}, "buy": trade(uid)},
            [("sec", "buy")],
            entries={"entry": ["sec"]},
        )
        scene.run(*workflow, advance_clock=False)
        plan = scene.call("GET", "plans?status=pending")["items"][0]
        scene.advance(scene.clock.now() + timedelta(days=1))
        invalid = scene.call("GET", f"plans/{plan['plan_id']}")
        assert invalid["status"] == "invalid"
        (first,) = scene.call("GET", events)["items"]
        assert first["unit_risk_event"]["previous_trading_mode"] == "allow_all"
        assert first["unit_risk_event"]["new_trading_mode"] == "reduce_only"
        scene.wait_run(first["run_id"], advance_clock=False)
        scene.call("POST", f"units/{uid}/reset", {"cycle_id": unit["cycle_id"], "initial_cash": "5000"})
        reset, previous = scene.call("GET", events)["items"]
        assert previous["event_id"] == first["event_id"]
        assert reset["unit_risk_event"]["new_trading_mode"] == "paused"
        scene.wait_run(reset["run_id"], advance_clock=False)
        scene.advance(scene.clock.now() + timedelta(days=1))
        assert scene.call("GET", f"units/{uid}")["effective_trading_mode"] == "paused"
        assert scene.call("GET", events)["total"] == 2
        restored = scene.call("DELETE", f"units/{uid}/risk/override")
        assert restored["effective_trading_mode"] == "reduce_only"


def test_risk_event_expires_during_valuation(tmp_path, monkeypatch) -> None:
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as scene:
        unit = _risk_unit(scene, "行情耗时")
        uid = unit["unit_id"]
        _seed_holding(scene, unit, Security("SZ", "000002"), 6000, Decimal(10))
        events = _risk_listener(scene, [uid])
        original = scene.market_capability.quote_many

        def slow_quotes(*args, **kwargs):
            quotes = original(*args, **kwargs)
            scene.clock.at += timedelta(seconds=301)
            return quotes

        monkeypatch.setattr(scene.market_capability, "quote_many", slow_quotes)
        scene.call("PUT", f"units/{uid}/risk", {"total_position_pct": "0.3"})
        (event,) = scene.call("GET", events)["items"]
        assert event["status"] == "expired" and event["run_id"] is None


def test_unit_risk_event_keeps_queued_on_transient_read_failure(tmp_path, monkeypatch) -> None:
    from contracts.common import Problem, Rejected
    from tests.test_trading_journeys import Scene

    sec = Security("SZ", "000002", "万科A")
    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        unit = s.call(
            "POST",
            "units",
            {
                "name": "临时读取失败单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        _seed_holding(s, unit, sec, 6000, Decimal(10))

        orig_quote_many = s.market_capability.quote_many

        def fail_transient(secs, deadline, *, fields, stop=None):
            raise Rejected(Problem("read_failed", "行情临时超时"))

        monkeypatch.setattr(s.market_capability, "quote_many", fail_transient)

        other = _risk_unit(s, "空仓单元")["unit_id"]
        events = _risk_listener(s, [uid, other], overweight=True)
        s.call("PUT", f"units/{uid}/risk", {"total_position_pct": "0.30", "locked_today": False})
        s.call("PUT", f"units/{other}/risk", {"total_position_pct": "0.2"})
        assert [event["status"] for event in s.call("GET", events)["items"]] == ["queued", "queued"]
        s.call("PUT", f"units/{uid}/risk", {"total_position_pct": "0.90"})

        monkeypatch.setattr(s.market_capability, "quote_many", orig_quote_many)
        s.advance(s.clock.now() + timedelta(seconds=1))
        items = s.call("GET", events)["items"]
        assert [event["status"] for event in items] == ["expired", "expired"]
        facts = next(event["unit_risk_event"] for event in items if event["unit_risk_event"]["unit_id"] == uid)
        assert Decimal(facts["previous_total_position_pct"]) == 1
        assert Decimal(facts["new_total_position_pct"]) == Decimal("0.30")
        assert Decimal(facts["overweight_pct"]) == Decimal(facts["overweight_amount"]) == 0
        s.call("PUT", f"units/{uid}/risk", {"total_position_pct": "0.30"})
        assert s.call("GET", events)["items"][0]["status"] == "dispatched"


def test_unit_risk_node_and_archive_emit_committed_callback_immediately(tmp_path) -> None:
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        unit = s.call(
            "POST",
            "units",
            {
                "name": "提交后回调单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        committed: list[tuple[str, str, Decimal]] = []
        s.http.app.state.ledger.add_unit_risk_listener(
            lambda _tx, _change: None,
            on_committed=lambda change: committed.append((change.unit_id, change.new_mode, change.new_cap)),
        )

        wf_evt = s.call("POST", "workflows", {"name": "即时派发监听"})
        wid_evt = wf_evt["workflow_id"]
        g_evt = {
            "nodes": [
                _node(
                    "e_risk",
                    {
                        "kind": "trigger",
                        "name": "即时监听",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "any_tightening",
                            "only_when_overweight": False,
                        },
                    },
                ),
                _node("tk", {"kind": "take", "count": 5}, x=180),
            ],
            "edges": [_edge_dict("e1", "e_risk", "out", "tk", "in")],
        }
        _save_and_enable(s, wid_evt, g_evt, ("e_risk",))

        wf_src = s.call("POST", "workflows", {"name": "控仓源"})
        wid_src = wf_src["workflow_id"]
        g_src = {
            "nodes": [
                _node("t_src", {"kind": "trigger", "name": "控仓", "schedule": {"mode": "manual"}}),
                _node(
                    "ur",
                    {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "paused",
                        "total_position_pct": {"kind": "constant", "value": 0.4, "unit": "percent"},
                    },
                    x=180,
                ),
            ],
            "edges": [_edge_dict("e1", "t_src", "start", "ur", "start", "start")],
        }
        rev_src = _save_and_enable(s, wid_src, g_src, ("t_src",))
        _trigger_and_wait(s, wid_src, "t_src", rev_src, "immediate-commit")
        assert committed == [(uid, "paused", Decimal("0.4"))]
        _wait_until(
            lambda: any(
                e["status"] == "dispatched"
                for e in s.call("GET", f"workflows/{wid_evt}/entries/e_risk/events")["items"]
            ),
            timeout=2.0,
            wake=None,
            describe=lambda: s.call("GET", f"workflows/{wid_evt}/entries/e_risk/events")["items"],
        )

        s.call("POST", f"workflows/{wid_src}/archive")
        assert committed[-1] == (uid, "allow_all", Decimal(1))


def test_control_route_propagates_event_facts_only_to_active_post_gating_ports(tmp_path) -> None:
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as s:
        s.clock.at = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
        unit = s.call(
            "POST",
            "units",
            {
                "name": "门控传播单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        wf = s.call("POST", "workflows", {"name": "控制分流门控"})
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                _node(
                    "e_risk",
                    {
                        "kind": "trigger",
                        "name": "风控事件",
                        "schedule": {
                            "mode": "unit_risk_event",
                            "unit_ids": [uid],
                            "change_kind": "any_tightening",
                            "only_when_overweight": False,
                        },
                    },
                ),
                _node(
                    "rt",
                    {
                        "kind": "route",
                        "flow_mode": "control",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "rules": [
                            {
                                "port_id": "gated_hit",
                                "name": "连2次才放行",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "constant", "value": 1, "unit": "number"},
                                            "comparison": {
                                                "operator": "eq",
                                                "threshold": {"kind": "constant", "value": 1, "unit": "number"},
                                            },
                                        }
                                    ],
                                },
                                "confirmation": {"mode": "consecutive_count", "count": 2},
                                "pass_mode": "every_match",
                            }
                        ],
                    },
                    x=180,
                ),
                _node(
                    "c_hit",
                    {
                        "kind": "compute",
                        "flow_mode": "control",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "cap",
                                "unit": "percent",
                                "value": {"kind": "field", "namespace": "event", "field": "new_total_position_pct"},
                            }
                        ],
                    },
                    x=360,
                    y=-40,
                ),
            ],
            "edges": [
                _edge_dict("e1", "e_risk", "start", "rt", "start", "start"),
                _edge_dict("e2", "rt", "gated_hit", "c_hit", "start", "start"),
            ],
        }
        _save_and_enable(s, wid, graph, ("e_risk",))

        orig_execute = s.http.app.state.workflows._workers
        assert orig_execute is not None
        from scheduler.runner import Round

        captured: list[tuple[dict, dict, dict]] = []
        orig_publish = Round._publish_gated_route

        def spy_publish(self, step, state, gating):
            res = orig_publish(self, step, state, gating)
            captured.append(
                (dict(self._start_scalars), dict(self._start_order_events), dict(self._start_unit_risk_events))
            )
            return res

        Round._publish_gated_route = spy_publish
        try:
            s.call("PUT", f"units/{uid}/risk", {"total_position_pct": "0.80", "locked_today": False})
            _wait_until(
                lambda: len(captured) == 1,
                wake=s.wake_scheduler,
                describe=lambda: s.call("GET", f"workflows/{wid}/entries/e_risk/events")["items"],
            )
            scalars_1, order_1, risk_1 = captured[0]
            assert ("rt", "gated_hit") not in scalars_1
            assert ("rt", "gated_hit") not in order_1
            assert ("rt", "gated_hit") not in risk_1
            assert ("rt", "other") not in risk_1
        finally:
            Round._publish_gated_route = orig_publish
