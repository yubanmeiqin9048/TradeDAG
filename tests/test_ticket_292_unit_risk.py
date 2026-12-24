from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from math import nan

import pytest

from api.workflows import node_types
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
    ManualSchedule,
    Node,
    RouteNode,
    RouteRule,
    TriggerNode,
    UnitRiskNode,
    node_ports,
)
from scheduler.fields import collect_available_fields
from scheduler.graph import analyze, unit_ids, uses

BEIJING = timezone(timedelta(hours=8))
IDX_300 = Security("SH", "000300", "沪深300")


def _trigger(node_id: str = "trg", name: str = "入口") -> Node:
    return Node(node_id, 0, 0, True, TriggerNode("trigger", name, ManualSchedule("manual")))


def _start_edge(edge_id: str, src: str, dst: str, src_port: str = "start") -> Edge:
    return Edge(edge_id, src, src_port, dst, "start", "start")


def test_unit_risk_node_ports_and_catalog_registration() -> None:
    cfg = UnitRiskNode("unit_risk", ("u1",), "reduce_only", ConstantValue(0.5, "percent"), "trading_day", "回撤降仓")
    ports = node_ports(cfg)
    assert len(ports) == 1
    assert ports[0].port_id == "start"
    assert ports[0].direction == "in"
    assert ports[0].edge_kind == "start"
    assert ports[0].data_types == ()
    assert ports[0].min_edges == 1
    assert ports[0].max_edges is None

    types = node_types()
    assert len(types) == 15
    ur_type = next(t for t in types if t.kind == "unit_risk")
    assert ur_type.category == "action"
    assert ur_type.input_types == ()
    assert isinstance(ur_type.default_config, UnitRiskNode)


def test_unit_risk_graph_validation_and_available_fields() -> None:
    cap_expr = FieldRefValue("computed", "target_cap")
    ctrl_compute = Node(
        "comp",
        160,
        0,
        True,
        ComputeNode(
            "compute",
            (ComputedField("target_cap", ConstantValue(0.6, "percent"), "percent"),),
            flow_mode="control",
        ),
    )
    ur_valid = Node(
        "ur",
        320,
        0,
        True,
        UnitRiskNode("unit_risk", ("u1", "u2"), "allow_all", cap_expr, "permanent", "择时放开"),
    )
    valid_graph = Graph(
        (_trigger(), ctrl_compute, ur_valid),
        (_start_edge("e1", "trg", "comp"), _start_edge("e2", "comp", "ur")),
    )
    steps = analyze(valid_graph)
    assert [s.node.node_id for s in steps] == ["comp", "ur"]
    assert unit_ids(ur_valid.config) == ("u1", "u2")
    assert uses(ur_valid.config) == ()

    fields = collect_available_fields(valid_graph, "ur")
    field_keys = {(f.namespace, f.field) for f in fields}
    assert ("computed", "target_cap") in field_keys
    assert ("market_breadth", "up_ratio") in field_keys
    assert ("unit", "current_drawdown_pct") in field_keys
    assert ("position", "shares") not in field_keys

    ur_unit_ref = Node(
        "ur",
        160,
        0,
        True,
        UnitRiskNode(
            "unit_risk",
            ("u1",),
            "allow_all",
            FieldRefValue("unit", "effective_total_position_pct", unit_scope="fixed", unit_id="u-ref"),
        ),
    )
    assert unit_ids(ur_unit_ref.config) == ("u1", "u-ref")
    analyze(Graph((_trigger(), ur_unit_ref), (_start_edge("e1", "trg", "ur"),)))

    with pytest.raises(Rejected):
        analyze(
            Graph(
                (_trigger(), Node("ur", 160, 0, True, UnitRiskNode("unit_risk", (), "paused"))),
                (_start_edge("e1", "trg", "ur"),),
            )
        )

    with pytest.raises(Rejected):
        analyze(
            Graph(
                (_trigger(), Node("ur", 160, 0, True, UnitRiskNode("unit_risk", ("u1", "u1"), "paused"))),
                (_start_edge("e1", "trg", "ur"),),
            )
        )

    for bad_val in (0.0, -0.2, 1.01, nan):
        with pytest.raises(Rejected):
            analyze(
                Graph(
                    (
                        _trigger(),
                        Node(
                            "ur",
                            160,
                            0,
                            True,
                            UnitRiskNode("unit_risk", ("u1",), "allow_all", ConstantValue(bad_val, "percent")),
                        ),
                    ),
                    (_start_edge("e1", "trg", "ur"),),
                )
            )

    with pytest.raises(Rejected):
        analyze(
            Graph(
                (
                    _trigger(),
                    Node(
                        "ur",
                        160,
                        0,
                        True,
                        UnitRiskNode("unit_risk", ("u1",), "allow_all", FieldRefValue("market", "last")),
                    ),
                ),
                (_start_edge("e1", "trg", "ur"),),
            )
        )

    with pytest.raises(Rejected):
        analyze(Graph((_trigger(), Node("ur", 160, 0, True, UnitRiskNode("unit_risk", ("u1",), "paused"))), ()))

    ctrl_route = Node(
        "rt",
        160,
        0,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "r1",
                    "强市",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FieldRefValue("market_breadth", "up_ratio"),
                                Comparison("gt", ConstantValue(0.6, "percent")),
                            ),
                        ),
                    ),
                ),
            ),
            flow_mode="control",
        ),
    )
    ur_route = Node("ur", 320, 0, True, UnitRiskNode("unit_risk", ("u1",), "allow_all", ConstantValue(0.8, "percent")))
    steps_route = analyze(
        Graph(
            (_trigger(), ctrl_route, ur_route),
            (_start_edge("e1", "trg", "rt"), _start_edge("e2", "rt", "ur", src_port="r1")),
        )
    )
    assert [s.node.node_id for s in steps_route] == ["rt", "ur"]


def test_ledger_merge_apply_reconcile_and_hooks() -> None:
    from typing import cast

    from contracts.data import MarketData
    from contracts.ledger import (
        UnitConfig,
        UnitRiskChange,
        UnitRiskConstraint,
        merge_unit_risk_constraints,
    )
    from portfolio.ledger import WorkbenchLedger
    from tests.memory_uow import MemoryUnitOfWork

    day1 = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING).date()
    t1 = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)

    class _Clock:
        def __init__(self, current: datetime) -> None:
            self.current = current

        def now(self) -> datetime:
            return self.current

        def monotonic(self) -> float:
            return 0.0

    merged = merge_unit_risk_constraints(
        (
            UnitRiskConstraint("u1", "wf1", "e1", "allow_all", D("0.50"), "trading_day", day1, "r1", t1, "分支A"),
            UnitRiskConstraint("u1", "wf1", "e1", "reduce_only", D("0.30"), "permanent", day1, "r1", t1, "分支B"),
            UnitRiskConstraint("u1", "wf1", "e1", "allow_all", None, "trading_day", day1, "r1", t1, "分支A"),
        )
    )
    assert merged.trading_mode == "reduce_only"
    assert merged.total_position_pct == D("0.30")
    assert merged.validity == "permanent"
    assert merged.label == "分支A；分支B"

    mode_events: list[tuple[str, str]] = []
    risk_events: list[UnitRiskChange] = []
    uow = MemoryUnitOfWork()
    clock = _Clock(t1)
    ledger = WorkbenchLedger(
        uow,
        cast(MarketData, None),
        clock,
        on_unit_risk_mode_changed=lambda _tx, uid, mode: mode_events.append((uid, mode)),
    )
    ledger.add_unit_risk_listener(lambda _tx, change: risk_events.append(change))
    unit = ledger.create_unit(UnitConfig("风控账本", 5, max_total_position_pct=D("0.90")))
    uid = unit.unit_id

    c_e1 = UnitRiskConstraint(uid, "wf1", "e1", "reduce_only", D("0.50"), "trading_day", day1, "r1", t1, "择时")
    with uow.write() as tx:
        ledger.apply_entry_unit_risk_constraints_in_tx(
            tx, workflow_id="wf1", entry_id="e1", run_id="r1", constraints={uid: c_e1}
        )
    assert mode_events == [(uid, "reduce_only")]
    assert len(risk_events) == 1
    assert risk_events[0].previous_mode == "allow_all"
    assert risk_events[0].new_mode == "reduce_only"
    assert risk_events[0].previous_cap == D("0.90")
    assert risk_events[0].new_cap == D("0.50")
    assert risk_events[0].workflow_id == "wf1"
    assert risk_events[0].entry_id == "e1"
    assert risk_events[0].run_id == "r1"

    mode_events.clear()
    risk_events.clear()
    ledger.set_unit_risk_override(uid, trading_mode="allow_all", total_position_pct=D("0.80"), locked_today=True)
    risk_events.clear()
    mode_events.clear()
    c_e1_tight = UnitRiskConstraint(uid, "wf1", "e1", "paused", D("0.20"), "trading_day", day1, "r2", t1, "急跌")
    with uow.write() as tx:
        ledger.apply_entry_unit_risk_constraints_in_tx(
            tx, workflow_id="wf1", entry_id="e1", run_id="r2", constraints={uid: c_e1_tight}
        )
    assert mode_events == []
    assert risk_events == []
    with uow.read() as tx:
        locked_unit = ledger.get_unit(tx, uid)
    assert locked_unit.effective_trading_mode == "allow_all"
    assert locked_unit.effective_total_position_pct == D("0.80")
    assert locked_unit.risk_constraints == (c_e1_tight,)

    unlocked = ledger.clear_unit_risk_override(uid)
    assert unlocked.effective_trading_mode == "paused"
    assert unlocked.effective_total_position_pct == D("0.20")
    assert mode_events == [(uid, "paused")]

    risk_events.clear()
    with uow.write() as tx:
        removed = ledger.reconcile_workflow_risk_constraints_in_tx(tx, "wf1", frozenset())
    assert removed == 1
    with uow.read() as tx:
        restored = ledger.get_unit(tx, uid)
    assert restored.effective_trading_mode == "allow_all"
    assert restored.effective_total_position_pct == D("0.90")
    assert restored.risk_constraints == ()
    assert len(risk_events) == 1
    assert risk_events[0].previous_mode == "paused"
    assert risk_events[0].new_mode == "allow_all"


def _set_breadth(scene, *, up_ratio: D | None, trading_date) -> None:
    from app.plugin_api import MarketBreadth, Stamp

    now = scene.clock.now()
    scene.market_capability.breadth_live = MarketBreadth(
        trading_date=trading_date,
        stamp=Stamp("b-" + now.isoformat(), now, None, trading_date, "offline_market"),
        up_count=3000 if up_ratio is not None else None,
        down_count=2000 if up_ratio is not None else None,
        flat_count=0 if up_ratio is not None else None,
        up_ratio=up_ratio,
        limit_up_count=50,
        limit_down_count=5,
        broken_limit_count=10,
        seal_rate=D("0.83"),
        highest_board=5,
        total_amount=D(900000000000),
        problems=(),
    )


def _save_and_run_entry(
    s,
    wid: str,
    graph: dict,
    entry_id: str,
    *,
    live_auth: bool = False,
    sim_auth: bool = True,
    expected_status: str = "succeeded",
) -> tuple[str, str]:
    wf = s.call("GET", f"workflows/{wid}")
    saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})
    rev_id = saved["revision_id"]
    s.call("POST", f"workflows/{wid}/entries/{entry_id}/resume")
    s.call("PUT", f"workflows/{wid}/entries/{entry_id}/authorization", {"environment": "live", "authorized": live_auth})
    s.call(
        "PUT",
        f"workflows/{wid}/entries/{entry_id}/authorization",
        {"environment": "simulated", "authorized": sim_auth},
    )
    run = s.call("POST", f"workflows/{wid}/entries/{entry_id}/runs", {"revision_id": rev_id})
    s.wait_run(run["run_id"], expected_status=expected_status)
    return run["run_id"], rev_id


def test_http_unit_risk_multi_entry_alternation_parallel_permissions_and_errors(tmp_path) -> None:
    from contracts.common import Problem, Rejected
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as s:
        today = s.clock.now().astimezone(BEIJING).date()
        sim_unit = s.call(
            "POST",
            "units",
            {
                "name": "模拟择时单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "0.90",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        live_unit = s.call(
            "POST",
            "units",
            {
                "name": "实盘择时单元",
                "environment": "live",
                "max_holdings": 5,
                "max_total_position_pct": "0.90",
                "default_trading_mode": "allow_all",
            },
        )
        sim_id = sim_unit["unit_id"]
        live_id = live_unit["unit_id"]

        wf_a = s.call("POST", "workflows", {"name": "择时工作流A"})
        wid_a = wf_a["workflow_id"]
        graph_a = {
            "nodes": [
                {
                    "node_id": "e_timing",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "广度择时", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "rt",
                    "name": "广度分流",
                    "x": 180,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "flow_mode": "control",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "strong",
                                "name": "强市",
                                "custom_name": True,
                                "pass_mode": "every_match",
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
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 0.6, "unit": "percent"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "comp_cap",
                    "name": "计算上限",
                    "x": 360,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "flow_mode": "control",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "dyn_cap",
                                "unit": "percent",
                                "value": {"kind": "constant", "value": 0.8, "unit": "percent"},
                            }
                        ],
                    },
                },
                {
                    "node_id": "ur_strong",
                    "name": "放开",
                    "x": 540,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [sim_id, live_id],
                        "trading_mode": "allow_all",
                        "total_position_pct": {"kind": "field", "namespace": "computed", "field": "dyn_cap"},
                        "validity": "trading_day",
                        "label": "强市放开",
                    },
                },
                {
                    "node_id": "ur_weak",
                    "name": "防守",
                    "x": 360,
                    "y": 60,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [sim_id, live_id],
                        "trading_mode": "paused",
                        "total_position_pct": {"kind": "constant", "value": 0.2, "unit": "percent"},
                        "validity": "trading_day",
                        "label": "弱市暂停",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "e_timing",
                    "source_port_id": "start",
                    "target_node_id": "rt",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "start",
                    "source_node_id": "rt",
                    "source_port_id": "strong",
                    "target_node_id": "comp_cap",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e3",
                    "kind": "start",
                    "source_node_id": "comp_cap",
                    "source_port_id": "start",
                    "target_node_id": "ur_strong",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e4",
                    "kind": "start",
                    "source_node_id": "rt",
                    "source_port_id": "other",
                    "target_node_id": "ur_weak",
                    "target_port_id": "start",
                },
            ],
        }

        _set_breadth(s, up_ratio=D("0.30"), trading_date=today)
        run1, rev_a = _save_and_run_entry(s, wid_a, graph_a, "e_timing", live_auth=False, sim_auth=True)
        u_sim = s.call("GET", f"units/{sim_id}")
        u_live = s.call("GET", f"units/{live_id}")
        assert u_sim["effective_trading_mode"] == "paused"
        assert D(u_sim["effective_total_position_pct"]) == D("0.2")
        assert u_sim["risk_constraints"][0]["run_id"] == run1
        assert u_live["effective_trading_mode"] == "allow_all"
        assert D(u_live["effective_total_position_pct"]) == D("0.9")
        assert u_live["risk_constraints"] == []

        res1 = {r["node_id"]: r for r in s.call("GET", f"runs/{run1}/results")["items"]}
        outcomes_weak = {a["unit_id"]: a["outcome"] for a in res1["ur_weak"]["unit_risk_actions"]}
        assert outcomes_weak == {sim_id: "applied", live_id: "preview"}
        assert res1["ur_strong"]["status"] == "skipped"

        s.clock.at += timedelta(seconds=60)
        _set_breadth(s, up_ratio=None, trading_date=today)
        run_inc = s.call("POST", f"workflows/{wid_a}/entries/e_timing/runs", {"revision_id": rev_a})
        s.wait_run(run_inc["run_id"], expected_status="partial")
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "paused"
        assert D(u_sim["effective_total_position_pct"]) == D("0.2")

        s.clock.at += timedelta(seconds=60)
        s.market_capability.breadth_error = Rejected(Problem("read_failed", "上游行情中断"))
        run_fail = s.call("POST", f"workflows/{wid_a}/entries/e_timing/runs", {"revision_id": rev_a})
        s.wait_run(run_fail["run_id"], expected_status="failed")
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "paused"
        assert D(u_sim["effective_total_position_pct"]) == D("0.2")
        s.market_capability.breadth_error = None

        s.clock.at += timedelta(seconds=60)
        _set_breadth(s, up_ratio=D("0.75"), trading_date=today)
        run2 = s.call("POST", f"workflows/{wid_a}/entries/e_timing/runs", {"revision_id": rev_a})
        s.wait_run(run2["run_id"], expected_status="succeeded")
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "allow_all"
        assert D(u_sim["effective_total_position_pct"]) == D("0.8")
        assert len(u_sim["risk_constraints"]) == 1
        assert u_sim["risk_constraints"][0]["label"] == "强市放开"

        wf_b = s.call("POST", "workflows", {"name": "回撤保护工作流B"})
        wid_b = wf_b["workflow_id"]
        graph_b = {
            "nodes": [
                {
                    "node_id": "e_dd",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "并行保护", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ur_b1",
                    "name": "分支一",
                    "x": 180,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [sim_id],
                        "trading_mode": "reduce_only",
                        "total_position_pct": {"kind": "constant", "value": 0.5, "unit": "percent"},
                        "validity": "trading_day",
                        "label": "只减不增",
                    },
                },
                {
                    "node_id": "ur_b2",
                    "name": "分支二",
                    "x": 180,
                    "y": 40,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [sim_id],
                        "trading_mode": "allow_all",
                        "total_position_pct": {"kind": "constant", "value": 0.4, "unit": "percent"},
                        "validity": "permanent",
                        "label": "永久四成",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "eb1",
                    "kind": "start",
                    "source_node_id": "e_dd",
                    "source_port_id": "start",
                    "target_node_id": "ur_b1",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "eb2",
                    "kind": "start",
                    "source_node_id": "e_dd",
                    "source_port_id": "start",
                    "target_node_id": "ur_b2",
                    "target_port_id": "start",
                },
            ],
        }
        _save_and_run_entry(s, wid_b, graph_b, "e_dd", live_auth=False, sim_auth=True)
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "reduce_only"
        assert D(u_sim["effective_total_position_pct"]) == D("0.4")
        assert len(u_sim["risk_constraints"]) == 2
        b_con = next(c for c in u_sim["risk_constraints"] if c["workflow_id"] == wid_b)
        assert b_con["validity"] == "permanent"
        assert b_con["trading_mode"] == "reduce_only"
        assert D(b_con["total_position_pct"]) == D("0.4")
        assert b_con["label"] == "只减不增；永久四成"

        wf_err = s.call("POST", "workflows", {"name": "异常上限工作流"})
        wid_err = wf_err["workflow_id"]
        graph_err = {
            "nodes": [
                {
                    "node_id": "e_err",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "异常上限", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ur_err",
                    "name": "越界上限",
                    "x": 180,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [sim_id],
                        "trading_mode": "allow_all",
                        "total_position_pct": {"kind": "expression", "text": "1.5"},
                        "validity": "trading_day",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "ee1",
                    "kind": "start",
                    "source_node_id": "e_err",
                    "source_port_id": "start",
                    "target_node_id": "ur_err",
                    "target_port_id": "start",
                },
            ],
        }
        run_err, _ = _save_and_run_entry(s, wid_err, graph_err, "e_err", expected_status="failed")
        res_err = {r["node_id"]: r for r in s.call("GET", f"runs/{run_err}/results")["items"]}
        assert res_err["ur_err"]["unit_risk_actions"][0]["outcome"] == "error"
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "reduce_only"
        assert D(u_sim["effective_total_position_pct"]) == D("0.4")

        graph_b_removed = {
            "nodes": [
                graph_b["nodes"][0],
                {**graph_b["nodes"][1], "config": {**graph_b["nodes"][1]["config"], "unit_ids": [live_id]}},
            ],
            "edges": [graph_b["edges"][0]],
        }
        wf_b_cur = s.call("GET", f"workflows/{wid_b}")
        s.call(
            "POST",
            f"workflows/{wid_b}/revisions",
            {"expected_revision_id": wf_b_cur["revision_id"], "graph": graph_b_removed},
        )
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "allow_all"
        assert D(u_sim["effective_total_position_pct"]) == D("0.8")
        assert len(u_sim["risk_constraints"]) == 1

        s.call("POST", f"workflows/{wid_a}/archive")
        u_sim = s.call("GET", f"units/{sim_id}")
        assert u_sim["effective_trading_mode"] == "allow_all"
        assert D(u_sim["effective_total_position_pct"]) == D("0.9")
        assert u_sim["risk_constraints"] == []


def test_http_unit_risk_tightening_invalidates_unsent_buys_and_cross_day_cleanup(tmp_path) -> None:
    from contracts.common import Security
    from tests.test_trading_journeys import Scene

    sec_a = Security("SH", "600001", "甲股")
    with Scene(tmp_path).open() as s:
        today = s.clock.now().astimezone(BEIJING).date()
        unit = s.call(
            "POST",
            "units",
            {
                "name": "失效联动单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]

        wf_buy = s.call("POST", "workflows", {"name": "买入计划工作流"})
        wid_buy = wf_buy["workflow_id"]
        graph_buy = {
            "nodes": [
                {
                    "node_id": "t_buy",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "买", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "sec",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": sec_a.market, "code": sec_a.code, "name": sec_a.name}],
                    },
                },
                {
                    "node_id": "buy",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_shares",
                            "value": {"kind": "constant", "value": 100, "unit": "shares"},
                        },
                        "rule": {"priority": 0, "pricing": {"mode": "previous_close"}, "confirmation": "manual"},
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "eb1",
                    "kind": "start",
                    "source_node_id": "t_buy",
                    "source_port_id": "start",
                    "target_node_id": "sec",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "eb2",
                    "kind": "data",
                    "source_node_id": "sec",
                    "source_port_id": "out",
                    "target_node_id": "buy",
                    "target_port_id": "in",
                },
            ],
        }
        _save_and_run_entry(s, wid_buy, graph_buy, "t_buy")
        pending_before = s.call("GET", "plans?status=pending")["items"]
        assert len(pending_before) == 1
        assert pending_before[0]["side"] == "buy"

        wf_risk = s.call("POST", "workflows", {"name": "收紧工作流"})
        wid_risk = wf_risk["workflow_id"]
        graph_risk = {
            "nodes": [
                {
                    "node_id": "t_risk",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "收紧", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ur",
                    "name": "只减不增",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "reduce_only",
                        "validity": "trading_day",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "er1",
                    "kind": "start",
                    "source_node_id": "t_risk",
                    "source_port_id": "start",
                    "target_node_id": "ur",
                    "target_port_id": "start",
                },
            ],
        }
        _save_and_run_entry(s, wid_risk, graph_risk, "t_risk")
        assert s.call("GET", "plans?status=pending")["items"] == []
        invalidated = s.call("GET", f"plans/{pending_before[0]['plan_id']}")
        assert invalidated["status"] == "invalid"

        s.clock.at = datetime(today.year, today.month, today.day, 10, 0, tzinfo=BEIJING) + timedelta(days=1)
        next_day_unit = s.call("GET", f"units/{uid}")
        assert next_day_unit["effective_trading_mode"] == "allow_all"
        assert D(next_day_unit["effective_total_position_pct"]) == D(1)
        assert next_day_unit["risk_constraints"] == []


def test_http_unit_risk_dry_run_isolation_projection_and_entry_delete_cleanup(tmp_path) -> None:
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as s:
        unit = s.call(
            "POST",
            "units",
            {
                "name": "试运行控仓单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "0.90",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]

        wf_base = s.call("POST", "workflows", {"name": "基础约束"})
        wid_base = wf_base["workflow_id"]
        graph_base = {
            "nodes": [
                {
                    "node_id": "e_base",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "基础", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ur_base",
                    "name": "基础只减",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "reduce_only",
                        "total_position_pct": {"kind": "constant", "value": 0.7, "unit": "percent"},
                        "validity": "permanent",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "eb1",
                    "kind": "start",
                    "source_node_id": "e_base",
                    "source_port_id": "start",
                    "target_node_id": "ur_base",
                    "target_port_id": "start",
                },
            ],
        }
        _save_and_run_entry(s, wid_base, graph_base, "e_base")

        wf_dry = s.call("POST", "workflows", {"name": "试运行控仓"})
        wid_dry = wf_dry["workflow_id"]
        graph_dry = {
            "nodes": [
                {
                    "node_id": "e_dry",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "预览", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ur_1",
                    "name": "预览暂停",
                    "x": 180,
                    "y": -40,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "paused",
                        "total_position_pct": {"kind": "constant", "value": 0.4, "unit": "percent"},
                        "validity": "trading_day",
                        "label": "预览一",
                    },
                },
                {
                    "node_id": "ur_2",
                    "name": "预览放开",
                    "x": 180,
                    "y": 40,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "allow_all",
                        "total_position_pct": {"kind": "constant", "value": 0.6, "unit": "percent"},
                        "validity": "permanent",
                        "label": "预览二",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "ed1",
                    "kind": "start",
                    "source_node_id": "e_dry",
                    "source_port_id": "start",
                    "target_node_id": "ur_1",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "ed2",
                    "kind": "start",
                    "source_node_id": "e_dry",
                    "source_port_id": "start",
                    "target_node_id": "ur_2",
                    "target_port_id": "start",
                },
            ],
        }
        dry = s.call(
            "POST",
            f"workflows/{wid_dry}/dry-run",
            {"source_kind": "draft", "session_id": "sess-ur", "entry_id": "e_dry", "graph": graph_dry},
        )
        rep = dry["reports"][0]
        assert len(rep["preview_unit_risks"]) == 2
        for item in rep["preview_unit_risks"]:
            assert item["outcome"] == "preview"
            assert item["unit_id"] == uid
            assert item["previous_effective_mode"] == "reduce_only"
            assert D(item["previous_effective_cap"]) == D("0.7")
            assert item["effective_trading_mode"] == "paused"
            assert D(item["effective_total_position_pct"]) == D("0.4")

        after_dry = s.call("GET", f"units/{uid}")
        assert after_dry["effective_trading_mode"] == "reduce_only"
        assert D(after_dry["effective_total_position_pct"]) == D("0.7")
        assert len(after_dry["risk_constraints"]) == 1

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.80", "locked_today": True, "note": "人工锁"},
        )
        dry_locked = s.call(
            "POST",
            f"workflows/{wid_dry}/dry-run",
            {"source_kind": "draft", "session_id": "sess-ur", "entry_id": "e_dry", "graph": graph_dry},
        )
        locked_items = dry_locked["reports"][0]["preview_unit_risks"]
        assert locked_items[0]["outcome"] == "locked"
        assert locked_items[0]["effective_trading_mode"] == "allow_all"
        assert D(locked_items[0]["effective_total_position_pct"]) == D("0.8")
        s.call("DELETE", f"units/{uid}/risk/override")

        graph_bad = {
            "nodes": [
                graph_dry["nodes"][0],
                {
                    "node_id": "ur_bad",
                    "name": "越界",
                    "x": 180,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "paused",
                        "total_position_pct": {"kind": "expression", "text": "2"},
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "ebad",
                    "kind": "start",
                    "source_node_id": "e_dry",
                    "source_port_id": "start",
                    "target_node_id": "ur_bad",
                    "target_port_id": "start",
                },
            ],
        }
        dry_bad = s.call(
            "POST",
            f"workflows/{wid_dry}/dry-run",
            {"source_kind": "draft", "session_id": "sess-ur", "entry_id": "e_dry", "graph": graph_bad},
        )
        assert dry_bad["reports"][0]["preview_unit_risks"][0]["outcome"] == "error"

        wf_base_cur = s.call("GET", f"workflows/{wid_base}")
        s.call(
            "POST",
            f"workflows/{wid_base}/revisions",
            {"expected_revision_id": wf_base_cur["revision_id"], "graph": {"nodes": [], "edges": []}},
        )
        cleaned = s.call("GET", f"units/{uid}")
        assert cleaned["effective_trading_mode"] == "allow_all"
        assert D(cleaned["effective_total_position_pct"]) == D("0.9")
        assert cleaned["risk_constraints"] == []


def test_parallel_daily_and_permanent_constraints_keep_only_permanent_terms_next_day(tmp_path) -> None:
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as scene:
        uid = scene.call(
            "POST",
            "units",
            {
                "name": "混合期限",
                "environment": "simulated",
                "max_holdings": 5,
                "initial_cash": "100000",
            },
        )["unit_id"]
        workflow = scene.graph(
            {
                "daily": {
                    "kind": "unit_risk",
                    "unit_ids": [uid],
                    "trading_mode": "paused",
                    "validity": "trading_day",
                    "total_position_pct": {"kind": "constant", "value": 0.2, "unit": "percent"},
                    "label": "临时",
                },
                "long": {
                    "kind": "unit_risk",
                    "unit_ids": [uid],
                    "trading_mode": "reduce_only",
                    "validity": "permanent",
                    "total_position_pct": {"kind": "constant", "value": 0.7, "unit": "percent"},
                    "label": "长期",
                },
            },
            [],
            entries={"entry": ["daily", "long"]},
        )
        scene.run(*workflow, advance_clock=False)
        current = scene.call("GET", f"units/{uid}")
        assert len(current["risk_constraints"]) == 1
        assert current["effective_trading_mode"] == "paused"
        assert D(current["effective_total_position_pct"]) == D("0.2")
        scene.advance(scene.clock.now() + timedelta(days=1))
        next_day = scene.call("GET", f"units/{uid}")
        (remaining,) = next_day["risk_constraints"]
        assert remaining["label"] == "长期"
        assert next_day["effective_trading_mode"] == "reduce_only"
        assert D(next_day["effective_total_position_pct"]) == D("0.7")


def test_running_revision_only_writes_targets_still_covered_by_current_entry(tmp_path, monkeypatch) -> None:
    from threading import Event

    from tests.test_trading_journeys import Scene, source

    with Scene(tmp_path).open() as scene:
        removed, retained = [
            scene.call(
                "POST",
                "units",
                {
                    "name": name,
                    "environment": "simulated",
                    "max_holdings": 5,
                    "initial_cash": "100000",
                },
            )["unit_id"]
            for name in ("移除", "保留")
        ]
        wid, revision = scene.graph(
            {
                "source": source("morning_star"),
                "risk": {"kind": "unit_risk", "unit_ids": [removed, retained], "trading_mode": "paused"},
            },
            [],
            entries={"entry": ["source", "risk"]},
        )
        graph = scene.call("GET", f"workflows/{wid}/revisions/{revision}")["graph"]
        next(node for node in graph["nodes"] if node["node_id"] == "risk")["config"]["unit_ids"] = [retained]
        reading, release = Event(), Event()
        original = scene.source

        def delayed_source(*args, **kwargs):
            reading.set()
            assert release.wait(10), "未完成修订保存"
            return original(*args, **kwargs)

        monkeypatch.setattr(scene, "source", delayed_source)
        run_id = scene.run(wid, revision, wait=False)
        try:
            assert reading.wait(5), scene.call("GET", f"runs/{run_id}")
            scene.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": revision, "graph": graph})
        finally:
            release.set()
        scene.wait_run(run_id, advance_clock=False)
        assert scene.call("GET", f"units/{removed}")["risk_constraints"] == []
        (constraint,) = scene.call("GET", f"units/{retained}")["risk_constraints"]
        assert constraint["run_id"] == run_id


def test_http_unit_risk_does_not_commit_when_sibling_source_fails(tmp_path, monkeypatch) -> None:
    from contracts.common import Problem, Rejected
    from tests.test_trading_journeys import Scene

    with Scene(tmp_path).open() as s:
        unit = s.call(
            "POST",
            "units",
            {
                "name": "同轮故障保底单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "1",
                "default_trading_mode": "allow_all",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        groups = s.call("GET", "strategies")
        group = groups[0]
        strategy_id = group["strategies"][0]["strategy_id"]

        def fail_source(sid, trading_date, deadline, observed):
            raise Rejected(Problem("read_failed", "选股来源临时中断"))

        monkeypatch.setattr(s, "source", fail_source)

        wf = s.call("POST", "workflows", {"name": "并行故障工作流"})
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "t_mix",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "混合", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "src_bad",
                    "name": "故障来源",
                    "x": 180,
                    "y": -60,
                    "enabled": True,
                    "config": {
                        "kind": "source",
                        "plugin_id": group["plugin_id"],
                        "strategy_id": strategy_id,
                    },
                },
                {
                    "node_id": "ur_ok",
                    "name": "控仓",
                    "x": 180,
                    "y": 60,
                    "enabled": True,
                    "config": {
                        "kind": "unit_risk",
                        "unit_ids": [uid],
                        "trading_mode": "paused",
                        "total_position_pct": {"kind": "constant", "value": 0.1, "unit": "percent"},
                        "validity": "trading_day",
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "t_mix",
                    "source_port_id": "start",
                    "target_node_id": "src_bad",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "start",
                    "source_node_id": "t_mix",
                    "source_port_id": "start",
                    "target_node_id": "ur_ok",
                    "target_port_id": "start",
                },
            ],
        }
        run_id, _ = _save_and_run_entry(s, wid, graph, "t_mix", expected_status="partial")

        after = s.call("GET", f"units/{uid}")
        assert after["effective_trading_mode"] == "allow_all"
        assert D(after["effective_total_position_pct"]) == D(1)
        assert after["risk_constraints"] == []

        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}
        assert results["src_bad"]["status"] == "read_failed"
        assert results["ur_ok"]["unit_risk_actions"][0]["outcome"] == "error"
