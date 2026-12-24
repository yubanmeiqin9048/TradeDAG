from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from app.plugin_api import MarketBreadth, Quote, Security, Stamp
from contracts.common import BEIJING, PositionKey, Side
from contracts.ledger import Lot, TradingEnvironment, Unit, UnitConfig
from portfolio.valuation import compute_unit_pnl_and_drawdown
from storage.portfolio import ActiveCycleBaseline, LedgerPosting
from tests.test_trading_journeys import Scene

SEC_A = Security("SH", "600001", "示例甲")
SEC_B = Security("SZ", "000002", "示例乙")
IDX_300 = Security("SH", "000300", "沪深300")


def _make_quote(sec: Security, now: datetime, last: Decimal | None, prev_close: Decimal | None = Decimal(10)) -> Quote:
    stamp = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "offline_market")
    return Quote(
        security=sec,
        stamp=stamp,
        last=last,
        open=prev_close,
        previous_close=prev_close,
        change_pct=None if last is None or prev_close is None or prev_close <= 0 else (last / prev_close - 1) * 100,
        upper_limit=None,
        lower_limit=None,
        bids=(),
        asks=(),
        book_stamp=stamp,
        high=last,
        low=last,
        volume_shares=Decimal(100000),
        amount=Decimal(1000000),
        problems=(),
    )


def _sim_unit(
    cash: Decimal,
    *,
    reserved: Decimal = Decimal(0),
    effective_cap: Decimal = Decimal(1),
) -> Unit:
    return Unit(
        unit_id="u-sim",
        config=UnitConfig("模拟单元", max_holdings=5, max_total_position_pct=Decimal(1)),
        archived=False,
        cash=cash,
        reserved_cash=reserved,
        occupied_holding_quota=0,
        blockers=(),
        environment="simulated",
        cycle_id="c1",
        effective_trading_mode="allow_all",
        effective_total_position_pct=effective_cap,
    )


def _posting(
    *,
    fill_id: str,
    unit_id: str,
    cycle_id: str | None,
    environment: TradingEnvironment,
    security: Security,
    side: Side,
    trading_date: date,
    shares: int,
    amount: Decimal,
    fee: Decimal,
    cost_removed: Decimal = Decimal(0),
) -> LedgerPosting:
    return LedgerPosting(
        fill_id=fill_id,
        order_id=f"o-{fill_id}",
        plan_id=f"p-{fill_id}",
        unit_id=unit_id,
        cycle_id=cycle_id,
        environment=environment,
        security=security,
        side=side,
        trading_date=trading_date,
        shares=shares,
        amount=amount,
        fee=fee,
        cost_removed=cost_removed,
    )


def test_today_pnl_uses_previous_close_for_prior_holding_sold_today() -> None:
    d1 = date(2026, 3, 2)
    d2 = date(2026, 3, 3)
    unit = _sim_unit(Decimal(10140))
    postings = (
        _posting(
            fill_id="f1",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_A,
            side="buy",
            trading_date=d1,
            shares=100,
            amount=Decimal(1000),
            fee=Decimal(0),
        ),
        _posting(
            fill_id="f2",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_A,
            side="sell",
            trading_date=d2,
            shares=100,
            amount=Decimal(1140),
            fee=Decimal(0),
            cost_removed=Decimal(1000),
        ),
    )
    baseline = ActiveCycleBaseline(
        unit_id="u-sim",
        cycle_id="c1",
        started_at=datetime(2026, 3, 2, 9, 30, tzinfo=BEIJING),
        initial_cash=Decimal(10000),
        net_adjustment=Decimal(0),
    )

    today_pnl_pct, drawdown_pct, reason = compute_unit_pnl_and_drawdown(
        unit=unit,
        postings=postings,
        active_lots=(),
        cycle_baseline=baseline,
        today_adjustment=Decimal(0),
        prices={},
        previous_closes={SEC_A: Decimal(12)},
        today=d2,
    )

    assert reason is None
    assert today_pnl_pct == Decimal("-0.005882")
    assert drawdown_pct == Decimal(0)


def test_pnl_and_drawdown_exclude_simulated_cash_adjustment_and_include_unrealized() -> None:
    d1 = date(2026, 3, 2)
    d2 = date(2026, 3, 3)
    unit = _sim_unit(Decimal(50000))
    lot = Lot(
        lot_id="l1",
        position=PositionKey("u-sim", SEC_A),
        trading_date=d1,
        remaining_shares=1000,
        remaining_amount=Decimal(100000),
        remaining_fee=Decimal(0),
        fill_id="f1",
    )
    postings = (
        _posting(
            fill_id="f1",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_A,
            side="buy",
            trading_date=d1,
            shares=1000,
            amount=Decimal(100000),
            fee=Decimal(0),
        ),
    )
    baseline = ActiveCycleBaseline(
        unit_id="u-sim",
        cycle_id="c1",
        started_at=datetime(2026, 3, 2, 9, 30, tzinfo=BEIJING),
        initial_cash=Decimal(100000),
        net_adjustment=Decimal(50000),
    )

    today_pnl_pct, drawdown_pct, reason = compute_unit_pnl_and_drawdown(
        unit=unit,
        postings=postings,
        active_lots=(lot,),
        cycle_baseline=baseline,
        today_adjustment=Decimal(50000),
        prices={SEC_A: Decimal(90)},
        previous_closes={SEC_A: Decimal(100)},
        today=d2,
    )

    assert reason is None
    assert today_pnl_pct == Decimal("-0.100000")
    assert drawdown_pct == Decimal("0.066667")


def test_pnl_and_drawdown_missing_valuation_and_non_positive_base() -> None:
    d1 = date(2026, 3, 2)
    empty_live = Unit(
        unit_id="u-live",
        config=UnitConfig("空实盘", max_holdings=5),
        archived=False,
        cash=Decimal(0),
        reserved_cash=Decimal(0),
        occupied_holding_quota=0,
        blockers=(),
        environment="live",
    )
    today_pnl_pct, drawdown_pct, reason = compute_unit_pnl_and_drawdown(
        unit=empty_live,
        postings=(),
        active_lots=(),
        cycle_baseline=None,
        today_adjustment=Decimal(0),
        prices={},
        previous_closes={},
        today=d1,
    )
    assert today_pnl_pct is None
    assert drawdown_pct is None
    assert reason is not None

    funded_sim = _sim_unit(Decimal(1000))
    lot = Lot(
        lot_id="l1",
        position=PositionKey("u-sim", SEC_A),
        trading_date=d1,
        remaining_shares=100,
        remaining_amount=Decimal(9000),
        remaining_fee=Decimal(0),
        fill_id="f1",
    )
    baseline = ActiveCycleBaseline(
        unit_id="u-sim",
        cycle_id="c1",
        started_at=datetime(2026, 3, 2, 9, 30, tzinfo=BEIJING),
        initial_cash=Decimal(10000),
        net_adjustment=Decimal(0),
    )
    today_pnl_pct2, drawdown_pct2, reason2 = compute_unit_pnl_and_drawdown(
        unit=funded_sim,
        postings=(),
        active_lots=(lot,),
        cycle_baseline=baseline,
        today_adjustment=Decimal(0),
        prices={},
        previous_closes={},
        today=d1,
    )
    assert today_pnl_pct2 is None
    assert drawdown_pct2 is None
    assert reason2 is not None


def test_realized_peak_drawdown_tracks_prior_realized_high() -> None:
    d1 = date(2026, 3, 2)
    d2 = date(2026, 3, 3)
    d3 = date(2026, 3, 4)
    unit = _sim_unit(Decimal(108000))
    postings = (
        _posting(
            fill_id="f1",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_A,
            side="buy",
            trading_date=d1,
            shares=10000,
            amount=Decimal(100000),
            fee=Decimal(0),
        ),
        _posting(
            fill_id="f2",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_A,
            side="sell",
            trading_date=d2,
            shares=10000,
            amount=Decimal(120000),
            fee=Decimal(0),
            cost_removed=Decimal(100000),
        ),
        _posting(
            fill_id="f3",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_B,
            side="buy",
            trading_date=d2,
            shares=10000,
            amount=Decimal(120000),
            fee=Decimal(0),
        ),
        _posting(
            fill_id="f4",
            unit_id="u-sim",
            cycle_id="c1",
            environment="simulated",
            security=SEC_B,
            side="sell",
            trading_date=d3,
            shares=10000,
            amount=Decimal(108000),
            fee=Decimal(0),
            cost_removed=Decimal(120000),
        ),
    )
    baseline = ActiveCycleBaseline(
        unit_id="u-sim",
        cycle_id="c1",
        started_at=datetime(2026, 3, 2, 9, 30, tzinfo=BEIJING),
        initial_cash=Decimal(100000),
        net_adjustment=Decimal(0),
    )
    today_pnl_pct, drawdown_pct, reason = compute_unit_pnl_and_drawdown(
        unit=unit,
        postings=postings,
        active_lots=(),
        cycle_baseline=baseline,
        today_adjustment=Decimal(0),
        prices={},
        previous_closes={SEC_B: Decimal(12)},
        today=d3,
    )
    assert reason is None
    assert today_pnl_pct == Decimal("-0.100000")
    assert drawdown_pct == Decimal("0.100000")


def test_control_flow_ports_and_static_validation() -> None:
    import pytest

    from contracts.common import Rejected
    from contracts.formulas import (
        CompareCondition,
        Comparison,
        ConditionGroup,
        ConstantValue,
        FieldRefValue,
        SetStatValue,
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
        SourceNode,
        TriggerNode,
        node_ports,
    )
    from scheduler.fields import collect_available_fields
    from scheduler.graph import analyze

    ctrl_compute = ComputeNode(
        "compute",
        (
            ComputedField("强弱比", FieldRefValue("market_breadth", "up_ratio")),
            ComputedField("基准价", FieldRefValue("market", "last", security=IDX_300)),
            ComputedField(
                "回撤",
                FieldRefValue("unit", "current_drawdown_pct", unit_scope="fixed", unit_id="u1"),
            ),
        ),
        flow_mode="control",
    )
    c_ports = node_ports(ctrl_compute)
    assert [(p.port_id, p.direction, p.edge_kind, p.min_edges) for p in c_ports] == [
        ("start", "in", "start", 1),
        ("start", "out", "start", 0),
    ]

    stocks_compute = ComputeNode(
        "compute",
        (ComputedField("样本数", SetStatValue("count")),),
        flow_mode="stocks",
    )
    s_ports = node_ports(stocks_compute)
    assert [(p.port_id, p.direction, p.edge_kind, p.min_edges) for p in s_ports] == [
        ("in", "in", "data", 1),
        ("out", "out", "data", 0),
        ("start", "out", "start", 0),
    ]

    ctrl_route = RouteNode(
        "route",
        (
            RouteRule(
                "bull",
                "强势",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FieldRefValue("computed", "强弱比"),
                            Comparison("ge", ConstantValue(0.6, "percent")),
                        ),
                    ),
                ),
            ),
        ),
        flow_mode="control",
    )
    r_ports = node_ports(ctrl_route)
    assert [(p.port_id, p.direction, p.edge_kind) for p in r_ports] == [
        ("start", "in", "start"),
        ("bull", "out", "start"),
        ("other", "out", "start"),
        ("incomputable", "out", "start"),
    ]

    graph = Graph(
        nodes=(
            Node("trg", 0, 0, True, TriggerNode("trigger", "定时", ManualSchedule("manual"))),
            Node("c", 160, 0, True, ctrl_compute),
            Node("r", 320, 0, True, ctrl_route),
            Node("src", 480, 0, True, SourceNode("source", "p", "s")),
        ),
        edges=(
            Edge("e1", "trg", "start", "c", "start", "start"),
            Edge("e2", "c", "start", "r", "start", "start"),
            Edge("e3", "r", "bull", "src", "start", "start"),
        ),
    )
    steps = analyze(graph)
    assert [s.node.node_id for s in steps] == ["c", "r", "src"]

    avail_r = {(f.namespace, f.field) for f in collect_available_fields(graph, "r")}
    assert ("market_breadth", "up_ratio") in avail_r
    assert ("unit", "current_drawdown_pct") in avail_r
    assert ("computed", "强弱比") in avail_r
    assert ("position", "shares") not in avail_r
    assert ("source", "strategy_hit_count") not in avail_r
    assert ("sort", "rank") not in avail_r

    avail_src = {(f.namespace, f.field) for f in collect_available_fields(graph, "src")}
    assert ("computed", "强弱比") in avail_src

    forbidden_specs = [
        ("source", FieldRefValue("source", "strategy_hit_count")),
        ("position", FieldRefValue("position", "shares")),
        ("watchlist", FieldRefValue("watchlist", "entry_price")),
        ("trade", FieldRefValue("trade", "today_buy_count")),
        ("open_order", FieldRefValue("open_order", "inflight_buy_shares")),
        ("sort", FieldRefValue("sort", "rank")),
        ("market_no_sec", FieldRefValue("market", "last")),
        ("unit_no_id", FieldRefValue("unit", "total_position_pct")),
        ("set_stat", SetStatValue("count")),
    ]
    for label, spec in forbidden_specs:
        bad_compute = ComputeNode("compute", (ComputedField("x", spec),), flow_mode="control")
        bad_graph = Graph(
            nodes=(
                Node("trg", 0, 0, True, TriggerNode("trigger", "t", ManualSchedule("manual"))),
                Node("c", 160, 0, True, bad_compute),
            ),
            edges=(Edge("e1", "trg", "start", "c", "start", "start"),),
        )
        with pytest.raises(Rejected, match=".") as exc_info:
            analyze(bad_graph)
        assert exc_info.value.problem.code == "invalid", label


def _breadth(now: datetime, up_ratio: Decimal | None) -> MarketBreadth:
    day = now.astimezone(BEIJING).date()
    stamp = Stamp(uuid4().hex, now, None, day, "offline_market")
    return MarketBreadth(
        trading_date=day,
        stamp=stamp,
        up_count=3000 if up_ratio is not None else None,
        down_count=1500 if up_ratio is not None else None,
        flat_count=200 if up_ratio is not None else None,
        up_ratio=up_ratio,
        limit_up_count=60,
        limit_down_count=5,
        broken_limit_count=10,
        seal_rate=Decimal("0.8571"),
        highest_board=5,
        total_amount=Decimal(900000000000),
        problems=(),
    )


def _save_and_run_manual(
    s: Scene,
    wid: str,
    graph: dict,
    trigger_id: str = "trg",
    *,
    expected_status: str = "succeeded",
) -> tuple[str, str]:
    wf = s.call("GET", f"workflows/{wid}")
    saved = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph})
    rev_id = saved["revision_id"]
    s.call("POST", f"workflows/{wid}/entries/{trigger_id}/resume")
    s.call(
        "PUT",
        f"workflows/{wid}/entries/{trigger_id}/authorization",
        {"environment": "simulated", "authorized": True},
    )
    run = s.call("POST", f"workflows/{wid}/entries/{trigger_id}/runs", {"revision_id": rev_id})
    s.wait_run(run["run_id"], expected_status=expected_status)
    return run["run_id"], rev_id


def test_control_flow_e2e_scalar_propagation_and_branch_skip(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as s:
        unit = s.call(
            "POST",
            "units",
            {"name": "控制流单元", "environment": "simulated", "max_holdings": 5, "initial_cash": "100000"},
        )
        uid = unit["unit_id"]
        wf = s.call("POST", "workflows", {"name": "纯控制流择时"})
        wid = wf["workflow_id"]
        groups = s.call("GET", "strategies")
        strat = groups[0]["strategies"][0]
        plugin_id = groups[0]["plugin_id"]
        strategy_id = strat["strategy_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ctrl_c",
                    "name": "全局计算",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "flow_mode": "control",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "强弱比",
                                "unit": "percent",
                                "value": {"kind": "field", "namespace": "market_breadth", "field": "up_ratio"},
                            },
                            {
                                "kind": "field",
                                "name": "单股金额",
                                "unit": "yuan",
                                "value": {"kind": "constant", "value": 10000, "unit": "yuan"},
                            },
                        ],
                    },
                },
                {
                    "node_id": "ctrl_r",
                    "name": "择时分流",
                    "x": 340,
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
                                "port_id": "bull",
                                "name": "强势",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "computed", "field": "强弱比"},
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
                    "node_id": "sec_bull",
                    "name": "强势池",
                    "x": 540,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600001"}]},
                },
                {
                    "node_id": "buy_bull",
                    "name": "强势买入",
                    "x": 720,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "trade",
                        "action": "buy",
                        "unit_scope": "fixed",
                        "unit_ids": [uid],
                        "sizing": {
                            "mode": "fixed_amount",
                            "value": {"kind": "field", "namespace": "computed", "field": "单股金额"},
                        },
                        "rule": {"priority": 0, "pricing": {"mode": "previous_close"}, "confirmation": "manual"},
                    },
                },
                {
                    "node_id": "src_bear",
                    "name": "防守来源",
                    "x": 540,
                    "y": 140,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": plugin_id, "strategy_id": strategy_id},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "ctrl_c",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "start",
                    "source_node_id": "ctrl_c",
                    "source_port_id": "start",
                    "target_node_id": "ctrl_r",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e3",
                    "kind": "start",
                    "source_node_id": "ctrl_r",
                    "source_port_id": "bull",
                    "target_node_id": "sec_bull",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e4",
                    "kind": "data",
                    "source_node_id": "sec_bull",
                    "source_port_id": "out",
                    "target_node_id": "buy_bull",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e5",
                    "kind": "start",
                    "source_node_id": "ctrl_r",
                    "source_port_id": "other",
                    "target_node_id": "src_bear",
                    "target_port_id": "start",
                },
            ],
        }

        s.market_capability.breadth_live = _breadth(s.clock.now(), Decimal("0.7"))
        s.market_capability.calls.clear()
        s.requests.clear()
        run1_id, rev_id = _save_and_run_manual(s, wid, graph)
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run1_id}/results")["items"]}
        r_ports = {p["port_id"]: p for p in results["ctrl_r"]["ports"]}
        assert r_ports["bull"]["status"] == "succeeded" and r_ports["bull"]["total"] == 1
        assert r_ports["other"]["status"] == "skipped" and r_ports["other"]["total"] == 0
        assert r_ports["incomputable"]["status"] == "skipped" and r_ports["incomputable"]["total"] == 0
        assert results["sec_bull"]["status"] == "succeeded"
        assert results["buy_bull"]["status"] == "succeeded"
        assert results["src_bear"]["status"] == "skipped"
        assert s.requests == []

        plans = s.call("GET", "plans")["items"]
        assert len(plans) == 1
        assert Decimal(plans[0]["limit_price"]) * plans[0]["shares"] <= Decimal(10000)
        assert plans[0]["shares"] == 900

        s.clock.at += timedelta(seconds=120)
        s.market_capability.breadth_live = _breadth(s.clock.now(), None)
        s.market_capability.calls.clear()
        run_inc = s.call("POST", f"workflows/{wid}/entries/trg/runs", {"revision_id": rev_id})
        s.wait_run(run_inc["run_id"], expected_status="partial")
        res_inc = {r["node_id"]: r for r in s.call("GET", f"runs/{run_inc['run_id']}/results")["items"]}
        inc_ports = {p["port_id"]: p for p in res_inc["ctrl_r"]["ports"]}
        assert inc_ports["incomputable"]["status"] == "succeeded" and inc_ports["incomputable"]["total"] == 1
        assert inc_ports["bull"]["status"] == "skipped"
        assert inc_ports["other"]["status"] == "skipped"
        assert res_inc["sec_bull"]["status"] == "skipped"
        assert res_inc["buy_bull"]["status"] == "skipped"
        assert res_inc["src_bear"]["status"] == "skipped"
        assert not [c for c in s.market_capability.calls if c[0] == "quote"]
        assert s.requests == []


def test_control_flow_global_condition_history_and_dry_run_isolation(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as s:
        wf = s.call("POST", "workflows", {"name": "全局防抖"})
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ctrl_r",
                    "name": "连续强势",
                    "x": 200,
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
                                "port_id": "bull",
                                "name": "强势确认",
                                "custom_name": True,
                                "confirmation": {"mode": "consecutive_count", "count": 2, "seconds": 0},
                                "pass_mode": "first_match",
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
                    "node_id": "sec_out",
                    "name": "目标池",
                    "x": 420,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600001"}]},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "ctrl_r",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "start",
                    "source_node_id": "ctrl_r",
                    "source_port_id": "bull",
                    "target_node_id": "sec_out",
                    "target_port_id": "start",
                },
            ],
        }
        s.market_capability.breadth_live = _breadth(s.clock.now(), Decimal("0.75"))
        run1_id, rev_id = _save_and_run_manual(s, wid, graph)
        res1 = {r["node_id"]: r for r in s.call("GET", f"runs/{run1_id}/results")["items"]}
        assert {p["port_id"]: p["status"] for p in res1["ctrl_r"]["ports"]}["bull"] == "skipped"
        assert res1["sec_out"]["status"] == "skipped"

        dry = s.call(
            "POST",
            f"workflows/{wid}/dry-run",
            {"graph": graph, "source_kind": "revision", "entry_id": "trg", "session_id": "sess-1"},
        )
        dry_res = {r["node_id"]: r for r in dry["reports"][0]["node_results"]}
        assert {p["port_id"]: p["status"] for p in dry_res["ctrl_r"]["ports"]}["bull"] == "succeeded"
        assert dry_res["sec_out"]["status"] == "succeeded"

        s.clock.at += timedelta(seconds=5)
        s.market_capability.breadth_live = _breadth(s.clock.now(), Decimal("0.75"))
        run2_id = s.call("POST", f"workflows/{wid}/entries/trg/runs", {"revision_id": rev_id})["run_id"]
        s.wait_run(run2_id)
        res2 = {r["node_id"]: r for r in s.call("GET", f"runs/{run2_id}/results")["items"]}
        assert {p["port_id"]: p["status"] for p in res2["ctrl_r"]["ports"]}["bull"] == "succeeded"
        assert res2["sec_out"]["status"] == "succeeded"

        s.clock.at += timedelta(seconds=5)
        s.market_capability.breadth_live = _breadth(s.clock.now(), Decimal("0.75"))
        run3_id = s.call("POST", f"workflows/{wid}/entries/trg/runs", {"revision_id": rev_id})["run_id"]
        s.wait_run(run3_id)
        res3 = {r["node_id"]: r for r in s.call("GET", f"runs/{run3_id}/results")["items"]}
        assert {p["port_id"]: p["status"] for p in res3["ctrl_r"]["ports"]}["bull"] == "skipped"
        assert res3["sec_out"]["status"] == "skipped"


def test_stocks_compute_forwards_set_stat_and_control_trial(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as s:
        wf = s.call("POST", "workflows", {"name": "集合统计入控制流"})
        wid = wf["workflow_id"]
        unit = s.call(
            "POST",
            "units",
            {"name": "试算单元", "environment": "simulated", "max_holdings": 5, "initial_cash": "50000"},
        )
        uid = unit["unit_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "pool",
                    "name": "观测池",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "600001"}, {"market": "SZ", "code": "000002"}],
                    },
                },
                {
                    "node_id": "stat_c",
                    "name": "统计",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "flow_mode": "stocks",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "样本数",
                                "unit": "number",
                                "value": {"kind": "set_stat", "stat": "count"},
                            },
                        ],
                    },
                },
                {
                    "node_id": "ctrl_r",
                    "name": "门控",
                    "x": 480,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "flow_mode": "control",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": False,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "enough",
                                "name": "足够",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {"kind": "field", "namespace": "computed", "field": "样本数"},
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 2, "unit": "number"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "out_ok",
                    "name": "放行",
                    "x": 660,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "securities", "securities": [{"market": "SH", "code": "600003"}]},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "pool",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "pool",
                    "source_port_id": "out",
                    "target_node_id": "stat_c",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e3",
                    "kind": "start",
                    "source_node_id": "stat_c",
                    "source_port_id": "start",
                    "target_node_id": "ctrl_r",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e4",
                    "kind": "start",
                    "source_node_id": "ctrl_r",
                    "source_port_id": "enough",
                    "target_node_id": "out_ok",
                    "target_port_id": "start",
                },
            ],
        }
        run_id, _ = _save_and_run_manual(s, wid, graph)
        results = {r["node_id"]: r for r in s.call("GET", f"runs/{run_id}/results")["items"]}
        assert {p["port_id"]: p["status"] for p in results["ctrl_r"]["ports"]}["enough"] == "succeeded"
        assert results["out_ok"]["status"] == "succeeded"

        ctrl_graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "t", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "c",
                    "name": "单元试算",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "flow_mode": "control",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "预算",
                                "unit": "yuan",
                                "value": {
                                    "kind": "field",
                                    "namespace": "unit",
                                    "field": "incrementable_budget",
                                    "unit_scope": "fixed",
                                    "unit_id": uid,
                                },
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "c",
                    "target_port_id": "start",
                }
            ],
        }
        trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "collection",
                "graph": ctrl_graph,
                "node_id": "c",
                "field_index": 0,
                "value_spec": {
                    "kind": "field",
                    "namespace": "unit",
                    "field": "incrementable_budget",
                    "unit_scope": "fixed",
                    "unit_id": uid,
                },
            },
        )
        assert len(trial["items"]) == 1
        assert trial["items"][0]["status"] == "ok"
        assert trial["items"][0]["outputs"]["incrementable_budget"] == 50000.0


def test_control_flow_unit_risk_fields_e2e(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as s:
        unit = s.call(
            "POST",
            "units",
            {
                "name": "风控指标单元",
                "environment": "simulated",
                "max_holdings": 5,
                "max_total_position_pct": "0.8",
                "default_trading_mode": "allow_all",
                "default_total_position_pct": "0.5",
                "initial_cash": "100000",
            },
        )
        uid = unit["unit_id"]
        wf = s.call("POST", "workflows", {"name": "读取单元风控指标"})
        wid = wf["workflow_id"]
        graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "ctrl_c",
                    "name": "风控读数",
                    "x": 180,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "flow_mode": "control",
                        "fields": [
                            {
                                "kind": "field",
                                "name": name,
                                "unit": unit_hint,
                                "value": {
                                    "kind": "field",
                                    "namespace": "unit",
                                    "field": field_name,
                                    "unit_scope": "fixed",
                                    "unit_id": uid,
                                },
                            }
                            for name, field_name, unit_hint in (
                                ("总仓位", "total_position_pct", "percent"),
                                ("含在途仓位", "position_with_open_orders_pct", "percent"),
                                ("仓位上限", "effective_total_position_pct", "percent"),
                                ("增持预算", "incrementable_budget", "yuan"),
                                ("超仓", "overweight_pct", "percent"),
                                ("当日盈亏", "today_pnl_pct", "percent"),
                                ("当前回撤", "current_drawdown_pct", "percent"),
                            )
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "ctrl_c",
                    "target_port_id": "start",
                }
            ],
        }
        run_id, _ = _save_and_run_manual(s, wid, graph)
        members = s.call("GET", f"runs/{run_id}/nodes/ctrl_c/ports/start/members")["items"]
        assert len(members) == 1
        values = {cv["name"]: cv["value"] for cv in members[0]["computed_fields"]}
        assert values == {
            "总仓位": 0.0,
            "含在途仓位": 0.0,
            "仓位上限": 0.5,
            "增持预算": 50000.0,
            "超仓": 0.0,
            "当日盈亏": 0.0,
            "当前回撤": 0.0,
        }


def test_is_scalar_value_spec_allows_breadth_only_expression_and_global_formula_use() -> None:
    from contracts.data import InputSpec
    from contracts.formulas import ExpressionValue, FormulaOutputValue, FormulaUse
    from contracts.workflows import (
        ComputedField,
        ComputeNode,
        Edge,
        Graph,
        ManualSchedule,
        Node,
        SecuritiesNode,
        TriggerNode,
    )
    from scheduler.fields import collect_available_fields, compute_node_emitted_fields, is_scalar_value_spec
    from scheduler.store import dump

    breadth_expr = ExpressionValue("全市场上涨占比")
    stock_expr = ExpressionValue("C / REF(C, 1) - 1")
    codelike_expr = ExpressionValue("CODELIKE('60')")
    global_use = FormulaUse("f_breadth", ("UP_RATIO",), {}, InputSpec("day", "none", True, 60))
    global_formula = FormulaOutputValue(global_use, "UP_RATIO")

    assert is_scalar_value_spec(breadth_expr) is True
    assert is_scalar_value_spec(stock_expr) is False
    assert is_scalar_value_spec(codelike_expr) is False
    assert is_scalar_value_spec(global_formula) is False
    assert is_scalar_value_spec(global_formula, known_global_uses=frozenset({dump(global_use)})) is True

    stocks_comp = Node(
        "comp_s",
        240,
        0,
        True,
        ComputeNode(
            "compute",
            (
                ComputedField("breadth_ratio", breadth_expr, "percent"),
                ComputedField("stock_ret", stock_expr, "percent"),
            ),
            flow_mode="stocks",
        ),
    )
    emitted = {m.name: m.is_scalar for m in compute_node_emitted_fields(stocks_comp)}
    assert emitted == {"breadth_ratio": True, "stock_ret": False}

    graph = Graph(
        (
            Node("t", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("s", 120, 0, True, SecuritiesNode("securities", (SEC_A,))),
            stocks_comp,
            Node("ctrl", 360, 0, True, ComputeNode("compute", (), flow_mode="control")),
        ),
        (
            Edge("e1", "t", "start", "s", "start", "start"),
            Edge("e2", "s", "out", "comp_s", "in", "data"),
            Edge("e3", "comp_s", "start", "ctrl", "start", "start"),
        ),
    )
    downstream_names = {(f.namespace, f.field) for f in collect_available_fields(graph, "ctrl")}
    assert ("computed", "breadth_ratio") in downstream_names
    assert ("computed", "stock_ret") not in downstream_names
