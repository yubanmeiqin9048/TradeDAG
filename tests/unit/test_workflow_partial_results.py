from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest
from tradedag_sdk.data import Bar, History, InputSpec, Quote, SecurityFacts, Stamp

from tests.support.market_fake import configure_batches
from tests.unit.test_formula_engine import NOW, expression
from tests.unit.test_workflow_calculation import SEC, _filters, _n, _snap
from tests.unit.test_workflow_service import _finished, _ready
from tradedag.formula.engine import evaluate
from tradedag.formula.models import (
    CompareCondition,
    ConstantValue,
    Definition,
    Dependencies,
    FieldRefValue,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    Output,
    PositionContext,
)
from tradedag.formula.validation import dependencies, select
from tradedag.kernel.types import PositionKey, Problem, Rejected, Security
from tradedag.sources.models import SourceResult
from tradedag.trading.models import Position, Unit, UnitConfig
from tradedag.workflow.collections import combine
from tradedag.workflow.graph import dump
from tradedag.workflow.models import (
    Comparison,
    ComputedValue,
    ConditionGroup,
    Edge,
    Graph,
    Member,
    PositionsNode,
    Pricing,
    RouteNode,
    RouteRule,
    SetNode,
    SortNode,
    SortTerm,
    TakeNode,
    TradeNode,
    TradeRule,
    TradeSizing,
)
from tradedag.workflow.nodes.common import Evidence, RoundCache
from tradedag.workflow.nodes.route import calculate_route

BAD = Security("SZ", "000001")


def _member(security, problem=None):
    return Member(security, (), (), None, None, None, None, problem)


@pytest.mark.parametrize(
    ("operation", "left", "right", "expected"),
    [
        ("difference", "valid", "unknown", "unknown"),
        ("difference", "unknown", "valid", "absent"),
        ("difference", "unknown", "absent", "unknown"),
        ("difference", "valid", "absent", "valid"),
        ("intersection", "valid", "unknown", "unknown"),
        ("intersection", "unknown", "absent", "absent"),
        ("union", "valid", "unknown", "valid"),
        ("union", "unknown", "absent", "unknown"),
    ],
)
def test_set_operations_keep_unknown_distinct_from_absent(operation, left, right, expected):
    unknown = _member(BAD, Problem("missing_input", "缺少现价", node_id="filter", subject=BAD))
    unknown = replace(unknown, computed_fields=(ComputedValue("old", "旧节点", "out", 123.0),))
    states = {"valid": (_member(BAD),), "unknown": (unknown,), "absent": ()}
    port_a = "minuend" if operation == "difference" else "in"
    port_b = "subtrahend" if operation == "difference" else "in"
    forward = combine(SetNode("set", operation), ((port_a, states[left]), (port_b, states[right])))
    reversed_order = combine(SetNode("set", operation), ((port_b, states[right]), (port_a, states[left])))
    assert forward == reversed_order
    if expected == "absent":
        assert forward == ()
    else:
        assert len(forward) == 1
        assert (forward[0].problem is not None) == (expected == "unknown")
        if expected == "valid":
            assert all(cv.source_node_id != "old" for cv in forward[0].computed_fields)


def test_difference_connection_order_does_not_change_result():
    a = _member(SEC)
    b = _member(BAD)
    first = combine(SetNode("set", "difference"), (("minuend", (a, b)), ("subtrahend", (b,))))
    second = combine(SetNode("set", "difference"), (("subtrahend", (b,)), ("minuend", (a, b))))
    assert [m.subject for m in first] == [SEC]
    assert first == second


@pytest.mark.parametrize(
    ("operation", "value", "expected", "status", "skipped"),
    [
        ("difference", -1, [SEC], "partial", 1),
        ("intersection", 1, [SEC], "partial", 1),
        ("union", 1, [SEC, BAD], "succeeded", 0),
    ],
)
def test_partial_branch_merges_only_proven_members(workflow_setup, operation, value, expected, status, skipped):
    svc, formulas = _prepare(workflow_setup)

    def evaluate(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return {"out": value}

    formulas.evaluate.side_effect = evaluate
    filters = _filters()
    graph = Graph(
        (*filters.nodes[:2], _n("join", SetNode("set", operation))),
        (
            filters.edges[0],
            Edge("b-join", "first", "rule-1", "join", "subtrahend" if operation == "difference" else "in", "data"),
            Edge("a-join", "src", "out", "join", "minuend" if operation == "difference" else "in", "data"),
        ),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "merge")
    _finished(svc, run.run_id)
    join = next(n for n in svc.results(run.run_id).items if n.node_id == "join")
    assert join.status == status and join.skipped_total == skipped
    assert [m.subject for m in svc.members(join.result_id).items] == expected


def _prepare(workflow_setup):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC, BAD), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    return svc, formulas


def test_difference_does_not_reintroduce_skipped_member_and_api_keeps_reason(workflow_setup):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from tradedag.http.routes.workflows import router

    svc, formulas = _prepare(workflow_setup)

    def evaluate(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return {"out": -1}

    formulas.evaluate.side_effect = evaluate
    graph = _filters()
    graph = Graph(
        (*graph.nodes, _n("difference", SetNode("set", "difference"))),
        (
            *graph.edges,
            Edge("c", "src", "out", "difference", "minuend", "data"),
            Edge("d", "again", "rule-1", "difference", "subtrahend", "data"),
        ),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "difference")
    _finished(svc, run.run_id)
    states = {n.node_id: n for n in svc.results(run.run_id).items}
    assert states["first"].status == "partial" and states["first"].total == 1 and states["first"].skipped_total == 1
    assert [(p.port_id, p.total, p.skipped_total) for p in states["first"].ports] == [
        ("rule-1", 0, 1),
        ("other", 1, 1),
        ("incomputable", 1, 0),
    ]
    assert states["again"].status == "partial" and states["again"].total == 0 and states["again"].skipped_total == 1
    assert states["difference"].status == "partial" and states["difference"].skipped_total == 1
    assert [m.subject for m in svc.members(states["difference"].result_id).items] == [SEC]
    assert [m.subject for m in svc.members(states["difference"].result_id, skipped=True).items] == [BAD]

    app = FastAPI()
    app.state.workflows = svc
    app.include_router(router)
    client = TestClient(app)
    base = f"/api/workbench/runs/{run.run_id}/nodes/first/ports"
    assert client.get(f"{base}/rule-1/members").json()["items"] == []
    assert client.get(f"{base}/other/members").json()["total"] == 1
    assert client.get(f"/api/workbench/results/{states['first'].result_id}/rejected-members").status_code == 404
    skipped = client.get(f"{base}/rule-1/skipped-members").json()
    assert skipped["total"] == 1
    assert skipped["items"][0]["problem"]["message"] == "缺少现价"
    assert skipped["items"][0]["problem"]["node_id"] == "first"
    persisted = svc.members(states["first"].result_id, port_id="rule-1", skipped=True)
    assert persisted.total == 1
    problem = persisted.items[0].problem
    assert problem is not None and problem.subject == BAD


@pytest.mark.parametrize("scoped", [True, False])
def test_input_collection_only_skips_member_scoped_missing_data(workflow_setup, scoped):
    svc, formulas = _prepare(workflow_setup)
    market, clock = workflow_setup[3], workflow_setup[-1]
    formulas.dependencies.return_value = Dependencies((), ("last",), (), 0)
    formulas.evaluate.return_value = {"out": 1}

    def quote(security, deadline):
        if security == BAD:
            raise Rejected(Problem("missing_input", "输入缺失", subject=security if scoped else None))
        return Quote(
            security,
            Stamp("q", clock.now(), None, clock.now().date(), "行情"),
            Decimal(7),
            None,
            None,
            None,
            (),
            (),
            None,
            None,
            None,
            None,
            None,
            (),
        )

    market.quote.side_effect = quote
    wid, revision = _ready(svc, _filters())
    run = svc.trigger(wid, "entry", revision, "collection")
    _finished(svc, run.run_id)
    first = svc.results(run.run_id).items[1]
    assert first.status == ("partial" if scoped else "not_computable")
    assert first.total == (1 if scoped else 0)


@pytest.mark.parametrize("read_failed", [True, False])
def test_dynainfo_limit_read_failure_blocks_node_but_missing_limit_only_skips_member(workflow_setup, read_failed):
    svc, formulas = _prepare(workflow_setup)
    market, clock = workflow_setup[3], workflow_setup[-1]

    def snapshot(tx, run_id, use):
        snap = _snap(tx, run_id, use)
        return replace(snap, definition=replace(snap.definition, text="out:涨停价;"))

    formulas.snapshot.side_effect = snapshot
    formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))
    formulas.evaluate.side_effect = evaluate

    def facts(security, deadline, *, financial=False):
        del deadline, financial
        problems = (
            (Problem("read_failed", "涨停来源读取失败", subject=security, field="upper_limit"),)
            if read_failed and security == BAD
            else ()
        )
        return SecurityFacts(
            security,
            Stamp(security.code, clock.now(), None, clock.now().date(), "行情"),
            True,
            False,
            False,
            upper_limit=None if security == BAD else Decimal(8),
            lower_limit=None,
            problems=problems,
        )

    market.facts.side_effect = facts
    wid, revision = _ready(svc, _filters())
    run = svc.trigger(wid, "entry", revision, "limits")
    _finished(svc, run.run_id)
    states = {n.node_id: n for n in svc.results(run.run_id).items}
    first = states["first"]
    if read_failed:
        assert first.status == "read_failed" and first.total == first.skipped_total == 0
        assert first.problem is not None and first.problem.code == "read_failed"
        assert (first.problem.subject, first.problem.field, first.problem.function) == (
            BAD,
            "upper_limit",
            "涨停价",
        )
        assert states["again"].status == "blocked"
    else:
        assert first.status == "partial" and first.total == first.skipped_total == 1
        assert states["again"].status == "partial"


@pytest.mark.parametrize("missing_first", [True, False])
def test_skipped_quote_deadline_does_not_expire_valid_members(missing_first: bool) -> None:
    snapshot, _ = expression("结果:DYNAINFO(7);")
    evidence = Evidence(NOW + timedelta(seconds=180))
    quotes = {
        security: Quote(
            security,
            Stamp(security.code, NOW + timedelta(seconds=age), None, NOW.date(), "行情"),
            price,
            None,
            None,
            None,
            (),
            (),
            None,
            None,
            None,
            None,
            None,
            (),
        )
        for security, price, age in [(BAD, None, 0), (SEC, Decimal(7), 59)]
    }
    service = Mock()
    service.clock.now.return_value = NOW + timedelta(seconds=59)
    service.market.quote.side_effect = lambda security, deadline: quotes[security]
    configure_batches(service.market)
    service.formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))

    def compute(snap, inputs):
        if inputs.subject == BAD:
            service.clock.now.return_value += timedelta(seconds=2)
        return evaluate(snap, inputs)

    service.formulas.evaluate.side_effect = compute
    config = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FormulaOutputValue(snapshot.use, snapshot.use.outputs[0]),
                            Comparison("ge", ConstantValue(0), None),
                        ),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    members = tuple(_member(s) for s in ((BAD, SEC) if missing_first else (SEC, BAD)))

    def check() -> None:
        if service.clock.now() >= evidence.deadline:
            raise Rejected(Problem("expired", "原期限已到"))

    routed = calculate_route(
        service, "route", config, members, {dump(snapshot.use): snapshot}, RoundCache(), evidence, 60, check
    )
    (valid,) = routed.by_port["rule-1"]
    (skipped,) = routed.skipped
    assert routed.by_port["other"] == ()
    assert valid.subject == SEC
    measurement = valid.evaluations[0].condition.items[0].measurement
    assert measurement is not None and measurement.left_value == 7.0
    assert skipped.subject == BAD and skipped.problem is not None and skipped.problem.code == "missing_input"
    assert evidence.deadline == NOW + timedelta(seconds=119)
    assert tuple(evidence.stamps) == (SEC.code,)


def test_independent_rule_order_and_unknown_rule_do_not_change_quote_reads_or_valid_deadline() -> None:
    price, _ = expression("结果:DYNAINFO(7);")
    high, _ = expression("结果:DYNAINFO(5);")
    high = replace(
        high,
        snapshot_id="high",
        definition=replace(high.definition, formula_id="high"),
        use=replace(high.use, formula_id="high"),
    )
    service = Mock()
    service.clock.now.return_value = NOW
    reads: list[tuple[str, ...]] = []

    def quotes(securities, deadline, *, fields):
        reads.append(fields)
        return {
            security: Quote(
                security,
                Stamp(
                    "-".join(fields), NOW - timedelta(seconds=30 if "high" in fields else 0), None, NOW.date(), "行情"
                ),
                Decimal(7),
                None,
                None,
                None,
                (),
                (),
                None,
                high=Decimal(12),
                volume_shares=None,
                amount=None,
                low=None,
                problems=(),
            )
            for security in securities
        }

    service.market.quote_many.side_effect = quotes
    service.formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))

    def evaluate_fn(snapshot, inputs):
        if snapshot.use.formula_id == "high":
            raise Rejected(Problem("division_by_zero", "最高价不可计算"))
        return {"结果": 7}

    service.formulas.evaluate.side_effect = evaluate_fn
    snaps = {dump(s.use): s for s in (price, high)}
    price_rule = RouteRule(
        "price",
        "现价",
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(price.use, "结果"), Comparison("ge", ConstantValue(1))),)
        ),
    )
    high_rule = RouteRule(
        "high",
        "最高价",
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(high.use, "结果"), Comparison("ge", ConstantValue(1))),)
        ),
    )
    members = (_member(SEC),)
    evidence = Evidence(NOW + timedelta(seconds=180))
    deadline = NOW + timedelta(seconds=60)
    routed = calculate_route(
        service,
        "route",
        RouteNode("route", (price_rule, high_rule), match_mode="independent"),
        members,
        snaps,
        RoundCache(),
        evidence,
        60,
        lambda: None,
    )
    reordered = calculate_route(
        service,
        "route",
        RouteNode("route", (high_rule, price_rule), match_mode="independent"),
        members,
        snaps,
        RoundCache(),
        Evidence(NOW + timedelta(seconds=180)),
        60,
        lambda: None,
    )
    assert routed.by_port["price"] and reordered.by_port["price"]
    assert routed.skipped[0].subject == reordered.skipped[0].subject == SEC
    assert reads[:2] == reads[2:]
    assert evidence.deadline == deadline
    assert tuple(evidence.stamps) == ("last",)


def _position_setup(workflow_setup, count: int):
    svc, _, sources, market, formulas, ledger, execution, clock = workflow_setup
    unit = Unit("u1", UnitConfig("主单元", 10), False, Decimal(100000), Decimal(0), 0, ())
    ledger.units.side_effect = lambda tx, ids: (unit,) if "u1" in ids else ()
    positions = tuple(
        Position(
            PositionKey("u1", Security("SH", f"6000{i:02d}")),
            100,
            100,
            0,
            Decimal(10),
        )
        for i in range(count)
    )
    ledger.positions.side_effect = lambda tx, ids: positions
    return svc, sources, market, formulas, ledger, execution, clock, positions


def test_all_ten_positions_missing_ma60_publish_incomputable_and_rejudge_by_held_days(workflow_setup) -> None:
    svc, _, market, formulas, ledger, execution, clock, positions = _position_setup(workflow_setup, 10)
    now = clock.now()
    ma60_use = FormulaUse("ma60", ("均线",), {}, InputSpec("day", "none", False, 60))
    held_use = FormulaUse("held", ("持有天数",), {}, InputSpec("day", "none", False, 1))
    ma60_def = Definition("ma60", "MA60", "均线:MA(C,60);", (), (Output("均线", "number"),))
    held_def = Definition("held", "持有交易日数", "持有天数:持有交易日数;", (), (Output("持有天数", "number"),))

    def snap(tx, rid, u):
        defn = ma60_def if u.formula_id == "ma60" else held_def
        return FormulaSnapshot(f"snap-{u.formula_id}", rid, defn, u)

    formulas.snapshot.side_effect = snap
    formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    formulas.evaluate.side_effect = evaluate
    market.history.side_effect = lambda sec, spec, as_of, deadline: (_ for _ in ()).throw(
        Rejected(Problem("history_short", "历史 K 线不足 60 根", subject=sec))
    )

    def ledger_context(tx, pos: PositionKey, as_of, last, need_held_days=True):
        idx = int(pos.security.code[-2:])
        if idx >= 8:
            raise Rejected(Problem("missing_input", "持仓买入日记录缺失", subject=pos))
        held_days = 10 if idx < 5 else 2
        return PositionContext(pos, Decimal(10), now.date() - timedelta(days=held_days), held_days, None)

    ledger.context.side_effect = ledger_context
    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    route_ma60 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "高于均线",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(ma60_use, "均线"), Comparison("gt", ConstantValue(0))),),
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    route_held = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "持有满5日",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(5))),),
                ),
            ),
        ),
        match_mode="exclusive",
        show_other=True,
        show_incomputable=False,
    )
    sort_ma60 = SortNode("sort", "lexicographic", (SortTerm(FormulaOutputValue(ma60_use, "均线"), "descending", 1),))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r_ma60", route_ma60),
            _n("r_held", route_held),
            _n("sell_match", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
            _n("sell_other", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
            _n("sort_ma60", sort_ma60),
            _n("after_sort", TakeNode("take", 3)),
        ),
        (
            Edge("e0", "pos", "out", "r_ma60", "in", "data"),
            Edge("e1", "r_ma60", "incomputable", "r_held", "in", "data"),
            Edge("e2", "r_held", "rule-1", "sell_match", "in", "data"),
            Edge("e3", "r_held", "other", "sell_other", "in", "data"),
            Edge("e4", "pos", "out", "sort_ma60", "in", "data"),
            Edge("e5", "sort_ma60", "out", "after_sort", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "ten-missing-ma60")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert states["r_ma60"].status == "partial"
    assert states["r_ma60"].total == 0 and states["r_ma60"].skipped_total == 10
    assert [(p.port_id, p.status, p.total, p.skipped_total) for p in states["r_ma60"].ports] == [
        ("rule-1", "partial", 0, 10),
        ("other", "partial", 0, 10),
        ("incomputable", "succeeded", 10, 0),
    ]
    inc_members = svc.port_members(run.run_id, "r_ma60", "incomputable").items
    assert len(inc_members) == 10
    assert all(m.problem is not None and m.problem.code == "history_short" for m in inc_members)
    assert all(m.trade_restricted is True for m in inc_members)

    assert [(p.port_id, p.status, p.total, p.skipped_total) for p in states["r_held"].ports] == [
        ("rule-1", "partial", 5, 2),
        ("other", "partial", 3, 2),
        ("incomputable", "succeeded", 2, 0),
    ]
    held_inc = svc.port_members(run.run_id, "r_held", "incomputable").items
    assert len(held_inc) == 2
    assert all(m.problem is not None and m.problem.code == "missing_input" for m in held_inc)
    assert all(m.trade_restricted is False for m in svc.port_members(run.run_id, "r_held", "rule-1").items)
    assert all(m.trade_restricted is False for m in svc.port_members(run.run_id, "r_held", "other").items)

    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    sold_by_node = {
        nid: [intent.position for intent in intents if intent.node_id == nid] for nid in ("sell_match", "sell_other")
    }
    assert sold_by_node["sell_match"] == [p.position for p in positions[:5]]
    assert sold_by_node["sell_other"] == [p.position for p in positions[5:8]]

    assert states["sort_ma60"].status == "not_computable" and states["sort_ma60"].skipped_total == 10
    assert states["after_sort"].status == "blocked"


def test_mixed_union_and_pure_constant_rejudge_enforce_runtime_trade_eligibility(workflow_setup) -> None:
    svc, _, market, formulas, ledger, execution, clock, positions = _position_setup(workflow_setup, 3)
    now = clock.now()
    p0 = positions[0].position
    ma60_use = FormulaUse("ma60", ("均线",), {}, InputSpec("day", "none", False, 60))
    held_use = FormulaUse("held", ("持有天数",), {}, InputSpec("day", "none", False, 1))
    const_use = FormulaUse("const", ("常量",), {}, InputSpec("day", "none", False, 1))
    defs = {
        "ma60": Definition("ma60", "MA60", "均线:MA(C,60);", (), (Output("均线", "number"),)),
        "held": Definition("held", "持有天数", "持有天数:持有交易日数;", (), (Output("持有天数", "number"),)),
        "const": Definition("const", "纯常量", "常量:1;", (), (Output("常量", "number"),)),
    }
    formulas.snapshot.side_effect = lambda tx, rid, u: FormulaSnapshot(
        f"snap-{u.formula_id}", rid, defs[u.formula_id], u
    )
    formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    formulas.evaluate.side_effect = evaluate
    market.history.side_effect = lambda sec, spec, as_of, deadline: (_ for _ in ()).throw(
        Rejected(Problem("history_short", "历史 K 线不足 60 根", subject=sec))
    )
    ledger.context.side_effect = lambda tx, pos, as_of, last, need_held_days=True: PositionContext(
        pos, Decimal(10), now.date() - timedelta(days=10), 10 if pos == p0 else 1, None
    )

    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    route_ma60 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "均线",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(ma60_use, "均线"), Comparison("gt", ConstantValue(0))),),
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    route_normal = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "正常路径",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(5))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    route_const = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "纯常量",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(const_use, "常量"), Comparison("gt", ConstantValue(0))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r_ma60", route_ma60),
            _n("r_normal", route_normal),
            _n("r_const", route_const),
            _n("union", SetNode("set", "union")),
            _n("sell", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r_ma60", "in", "data"),
            Edge("e1", "pos", "out", "r_normal", "in", "data"),
            Edge("e2", "r_ma60", "incomputable", "r_const", "in", "data"),
            Edge("e3", "r_normal", "rule-1", "union", "in", "data"),
            Edge("e4", "r_const", "rule-1", "union", "in", "data"),
            Edge("e5", "union", "out", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "mixed-union-const")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    const_members = svc.port_members(run.run_id, "r_const", "rule-1").items
    assert len(const_members) == 3 and all(m.trade_restricted is True for m in const_members)
    assert states["sell"].status == "partial" and states["sell"].total == 1 and states["sell"].skipped_total == 2
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p0]


@pytest.mark.parametrize("failure_kind", ["market", "calendar", "source", "deadline", "engine"])
def test_public_failures_abort_route_without_publishing_incomputable_port(workflow_setup, failure_kind: str) -> None:
    svc, sources, market, formulas, ledger, execution, clock, _ = _position_setup(workflow_setup, 3)
    now = clock.now()
    held_use = FormulaUse("held", ("持有天数",), {}, InputSpec("day", "none", False, 1))
    ma_use = FormulaUse("ma", ("均线",), {}, InputSpec("day", "none", False, 5))
    held_def = Definition("held", "持有天数", "持有天数:持有交易日数;", (), (Output("持有天数", "number"),))
    ma_def = Definition("ma", "MA5", "均线:MA(C,5);", (), (Output("均线", "number"),))

    use = held_use if failure_kind == "calendar" else ma_use
    defn = held_def if failure_kind == "calendar" else ma_def
    formulas.snapshot.side_effect = lambda tx, rid, u: FormulaSnapshot(f"snap-{u.formula_id}", rid, defn, u)
    formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))

    if failure_kind == "source":
        from tradedag.workflow.models import SourceNode

        sources.candidates.side_effect = Rejected(Problem("read_failed", "选股来源读取失败"))
        route_primary = RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "主条件",
                    ConditionGroup(
                        "all",
                        (CompareCondition(FormulaOutputValue(ma_use, "均线"), Comparison("gt", ConstantValue(0))),),
                    ),
                ),
            ),
            match_mode="exclusive",
            show_incomputable=True,
        )
        route_alt = RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "替代",
                    ConditionGroup(
                        "all",
                        (CompareCondition(FormulaOutputValue(ma_use, "均线"), Comparison("gt", ConstantValue(1))),),
                    ),
                ),
            ),
            match_mode="exclusive",
        )
        graph = Graph(
            (
                _n("src", SourceNode("source", "niulai", "s")),
                _n("r1", route_primary),
                _n("r2", route_alt),
            ),
            (
                Edge("e0", "src", "out", "r1", "in", "data"),
                Edge("e1", "r1", "incomputable", "r2", "in", "data"),
            ),
        )
        wid, rev = _ready(svc, graph)
        run = svc.trigger(wid, "entry", rev, "pub-fail-source")
        _finished(svc, run.run_id)
        states = {s.node_id: s for s in svc.results(run.run_id).items}
        assert states["src"].status == "read_failed"
        assert states["r1"].status == "blocked" and states["r2"].status == "blocked"
        for pid in ("rule-1", "other", "incomputable"):
            assert svc.port_members(run.run_id, "r1", pid).items == ()
        execution.plan_batch.assert_not_called()
        return

    if failure_kind == "market":
        market.history.side_effect = Rejected(Problem("read_failed", "公共行情读取失败"))
        formulas.evaluate.side_effect = evaluate
    elif failure_kind == "calendar":
        ledger.context.side_effect = Rejected(Problem("missing_input", "日期超出 XSHG 日历覆盖。"))
        formulas.evaluate.side_effect = evaluate
    elif failure_kind == "deadline":

        def expire_on_history(sec, spec, as_of, deadline):
            clock.now.return_value = deadline + timedelta(seconds=1)
            raise Rejected(Problem("history_short", "短历史", subject=sec))

        market.history.side_effect = expire_on_history
        formulas.evaluate.side_effect = evaluate
    else:

        def fake_history(sec, spec, as_of, deadline):
            day = now.date()
            bar_rows = tuple(
                Bar(
                    now - timedelta(days=5 - idx),
                    now - timedelta(days=5 - idx) + timedelta(hours=4),
                    True,
                    Decimal(10),
                    Decimal(11),
                    Decimal(9),
                    Decimal(10) + idx,
                    Decimal(1000),
                    Decimal(10000),
                )
                for idx in range(5)
            )
            return History(sec, spec, Stamp(f"h-{sec.code}", now, None, day, "行情"), bar_rows)

        market.history.side_effect = fake_history
        formulas.evaluate.side_effect = Rejected(Problem("invalid", "引擎执行异常"))

    out_name = use.outputs[0]
    route_primary = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "主条件",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, out_name), Comparison("gt", ConstantValue(0))),)
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    route_alt = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "替代",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(1))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r1", route_primary),
            _n("r2", route_alt),
        ),
        (
            Edge("e0", "pos", "out", "r1", "in", "data"),
            Edge("e1", "r1", "incomputable", "r2", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, f"pub-fail-{failure_kind}")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert states["r1"].status not in ("succeeded", "partial")
    assert states["r1"].total == 0 and states["r1"].skipped_total == 0
    for pid in ("rule-1", "other", "incomputable"):
        port_res = svc.port_result(run.run_id, "r1", pid)
        assert port_res.status == states["r1"].status and port_res.total == 0
        assert svc.port_members(run.run_id, "r1", pid).items == ()
    assert states["r2"].status == "blocked"
    execution.plan_batch.assert_not_called()


def test_nested_route_incomputable_port_does_not_leak_upstream_unknown_members(workflow_setup) -> None:
    svc, _, market, formulas, ledger, execution, clock, positions = _position_setup(workflow_setup, 2)
    now = clock.now()
    p_ok, p_bad = positions[0].position, positions[1].position
    ma60_use = FormulaUse("ma60", ("均线",), {}, InputSpec("day", "none", False, 60))
    vol_use = FormulaUse("vol", ("量比",), {}, InputSpec("5m", "none", False, 5))
    held_use = FormulaUse("held", ("持有天数",), {}, InputSpec("day", "none", False, 1))
    defs = {
        "ma60": Definition("ma60", "MA60", "均线:MA(C,60);", (), (Output("均线", "number"),)),
        "vol": Definition("vol", "量比", "量比:MA(V,5);", (), (Output("量比", "number"),)),
        "held": Definition("held", "持有天数", "持有天数:持有交易日数;", (), (Output("持有天数", "number"),)),
    }
    formulas.snapshot.side_effect = lambda tx, rid, u: FormulaSnapshot(
        f"snap-{u.formula_id}", rid, defs[u.formula_id], u
    )
    formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))

    def fake_history(sec, spec, as_of, deadline):
        if sec == p_bad.security and spec.window == 60:
            raise Rejected(Problem("history_short", "历史不足 60 根", subject=sec))
        if sec == p_ok.security and spec.window == 5:
            raise Rejected(Problem("history_short", "历史不足 5 根", subject=sec))
        bars = tuple(
            Bar(
                now - timedelta(days=spec.window - idx),
                now - timedelta(days=spec.window - idx) + timedelta(hours=4),
                True,
                Decimal(10),
                Decimal(11),
                Decimal(9),
                Decimal(10) + idx,
                Decimal(1000),
                Decimal(10000),
            )
            for idx in range(spec.window)
        )
        return History(sec, spec, Stamp(f"h-{sec.code}-{spec.window}", now, None, now.date(), "行情"), bars)

    market.history.side_effect = fake_history
    formulas.evaluate.side_effect = evaluate
    ledger.context.side_effect = lambda tx, pos, as_of, last, need_held_days=True: PositionContext(
        pos, Decimal(10), now.date() - timedelta(days=10), 10, None
    )

    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    r1 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "均线达标",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(ma60_use, "均线"), Comparison("gt", ConstantValue(0))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    r2 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "量比达标",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(vol_use, "量比"), Comparison("gt", ConstantValue(0))),),
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    r3 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "持有重判",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(5))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r1", r1),
            _n("r2", r2),
            _n("r3", r3),
            _n("sell", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r1", "in", "data"),
            Edge("e1", "r1", "rule-1", "r2", "in", "data"),
            Edge("e2", "r2", "incomputable", "r3", "in", "data"),
            Edge("e3", "r3", "rule-1", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "nested-incomp-no-leak")
    _finished(svc, run.run_id)

    assert [m.subject for m in svc.port_members(run.run_id, "r2", "incomputable").items] == [p_ok.security]
    assert [m.subject for m in svc.port_members(run.run_id, "r2", "incomputable", skipped=True).items] == [
        p_bad.security
    ]
    trace = svc.member_trace(run.run_id, p_bad)
    assert [(hop.node_id, hop.port_id) for hop in trace.hops if hop.node_kind == "route"] == [("r1", "incomputable")]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p_ok]


def test_all_unknown_take_and_set_stay_partial_for_downstream_union_and_intersection(workflow_setup) -> None:
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    c_other = Security("SH", "600002")
    unit = Unit("u1", UnitConfig("主单元", 10), False, Decimal(100000), Decimal(0), 0, ())
    ledger.units.side_effect = lambda tx, ids: (unit,) if "u1" in ids else ()

    def candidates(plugin_id, strategy_id, day, deadline):
        members = (BAD, SEC) if strategy_id == "s1" else (c_other,)
        return SourceResult(
            plugin_id, strategy_id, day, "complete", members, clock.now(), snapshot_id=f"snap-{strategy_id}"
        )

    from tradedag.sources.models import Strategy

    sources.strategies.return_value = (Strategy("niulai", "s1", "策略1"), Strategy("niulai", "s2", "策略2"))
    sources.candidates.side_effect = candidates
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate_fn(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价", subject=BAD))
        return {"out": -1}

    formulas.evaluate.side_effect = evaluate_fn
    from tradedag.workflow.models import SourceNode, TradeNode, TradeSizing

    use = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
    route = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(0))),)
                ),
            ),
        ),
        match_mode="exclusive",
        show_other=True,
    )
    buy_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    graph = Graph(
        (
            _n("s1", SourceNode("source", "niulai", "s1")),
            _n("s2", SourceNode("source", "niulai", "s2")),
            _n("r1", route),
            _n("take_empty_unknown", TakeNode("take", 2)),
            _n("u_with_other", SetNode("set", "union")),
            _n("i_definitive_exclude", SetNode("set", "intersection")),
            _n("diff_all_unknown", SetNode("set", "difference")),
            _n("u_after_diff", SetNode("set", "union")),
            _n(
                "buy_union",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    buy_rule,
                ),
            ),
        ),
        (
            Edge("e0", "s1", "out", "r1", "in", "data"),
            Edge("e1", "r1", "rule-1", "take_empty_unknown", "in", "data"),
            Edge("e2", "take_empty_unknown", "out", "u_with_other", "in", "data"),
            Edge("e3", "r1", "other", "u_with_other", "in", "data"),
            Edge("e4", "take_empty_unknown", "out", "i_definitive_exclude", "in", "data"),
            Edge("e5", "s2", "out", "i_definitive_exclude", "in", "data"),
            Edge("e6", "take_empty_unknown", "out", "diff_all_unknown", "minuend", "data"),
            Edge("e7", "s2", "out", "diff_all_unknown", "subtrahend", "data"),
            Edge("e8", "diff_all_unknown", "out", "u_after_diff", "in", "data"),
            Edge("e9", "s2", "out", "u_after_diff", "in", "data"),
            Edge("e10", "u_after_diff", "out", "buy_union", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "all-unknown-set-take")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert states["take_empty_unknown"].status == "partial"
    assert states["u_with_other"].status == "partial"
    assert [m.subject for m in svc.members(states["u_with_other"].result_id).items] == [SEC]
    assert [m.subject for m in svc.members(states["u_with_other"].result_id, skipped=True).items] == [BAD]
    assert states["i_definitive_exclude"].status == "succeeded"
    assert states["i_definitive_exclude"].total == 0 and states["i_definitive_exclude"].skipped_total == 0
    assert states["diff_all_unknown"].status == "partial"
    assert states["u_after_diff"].status == "partial"
    assert [m.subject for m in svc.members(states["u_after_diff"].result_id).items] == [c_other]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position.security for intent in intents] == [c_other]


def test_difference_subtrahend_unknown_keeps_minuend_metadata_and_never_emits_trade_intent(workflow_setup) -> None:
    svc, _, _, formulas, ledger, execution, _clock, _ = _position_setup(workflow_setup, 0)
    p1 = PositionKey("u1", Security("SH", "600001"))
    p2 = PositionKey("u1", Security("SH", "600002"))
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p1, 200, 200, 0, Decimal(10)),
        Position(p2, 300, 300, 0, Decimal(12)),
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate_fn(snapshot, inputs):
        if inputs.subject == p1.security:
            raise Rejected(Problem("missing_input", "缺少报价", subject=p1.security))
        return {"out": -1}

    formulas.evaluate.side_effect = evaluate_fn
    use = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
    route = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r1", route),
            _n("diff", SetNode("set", "difference")),
            _n("sell", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r1", "in", "data"),
            Edge("e1", "pos", "out", "diff", "minuend", "data"),
            Edge("e2", "r1", "rule-1", "diff", "subtrahend", "data"),
            Edge("e3", "diff", "out", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "diff-sub-unknown")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert states["diff"].status == "partial"
    delivered = svc.members(states["diff"].result_id).items
    skipped = svc.members(states["diff"].result_id, skipped=True).items
    assert [(m.subject, m.shares) for m in delivered] == [(p2.security, 300)]
    assert len(skipped) == 1
    assert skipped[0].subject == p1.security and skipped[0].shares == 200
    assert skipped[0].problem is not None and skipped[0].problem.code == "missing_input"
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p2]


def test_combine_difference_with_unknown_subtrahend_preserves_minuend_source_and_shares() -> None:
    from tradedag.workflow.models import MemberHolding

    pos = PositionKey("u1", SEC)
    minuend = Member(
        replace(SEC, name="浦发"),
        ("src-a",),
        (),
        None,
        None,
        None,
        200,
        holdings=(MemberHolding("u1", 200, 200, Decimal(10)),),
    )
    sub_unknown = Member(SEC, ("src-b",), (), None, None, None, None, Problem("missing_input", "减数缺价", subject=pos))
    out = combine(SetNode("set", "difference"), (("minuend", (minuend,)), ("subtrahend", (sub_unknown,))))
    assert len(out) == 1
    assert out[0].subject == SEC
    assert out[0].shares == 200
    assert [h.unit_id for h in out[0].holdings] == ["u1"]
    assert out[0].security.name == "浦发"
    assert "src-a" in out[0].source_ids
    assert out[0].problem is not None and out[0].problem.code == "missing_input"


@pytest.mark.parametrize("independent", [False, True])
def test_same_route_multi_ports_into_same_set_fanout_nested_and_empty_merges(workflow_setup, independent) -> None:
    from tradedag.sources.models import Strategy
    from tradedag.workflow.models import SourceNode, TradeNode, TradeSizing

    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    s_a, s_b, s_c = Security("SH", "600001"), Security("SH", "600002"), Security("SH", "600003")
    unit = Unit("u1", UnitConfig("主单元", 10), False, Decimal(100000), Decimal(0), 0, ())
    ledger.units.side_effect = lambda tx, ids: (unit,) if "u1" in ids else ()
    sources.strategies.return_value = (Strategy("niulai", "main", "主来源"), Strategy("niulai", "empty", "空来源"))

    def candidates(plugin_id, strategy_id, day, deadline):
        members = (s_a, s_b, s_c) if strategy_id == "main" else ()
        return SourceResult(
            plugin_id, strategy_id, day, "complete", members, clock.now(), snapshot_id=f"snap-{strategy_id}"
        )

    sources.candidates.side_effect = candidates
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    values = {s_a: 25.0, s_b: 15.0, s_c: 5.0}
    eval_calls = 0

    def evaluate_fn(snapshot, inputs):
        nonlocal eval_calls
        eval_calls += 1
        return {"out": values[inputs.subject]}

    formulas.evaluate.side_effect = evaluate_fn
    use = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
    r1 = RouteNode(
        "route",
        (
            RouteRule(
                "tier-20",
                "高档",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(20))),)
                ),
            ),
            RouteRule(
                "tier-10",
                "中档",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(10))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    if independent:
        r1 = replace(r1, match_mode="independent")
    r2_nested = RouteNode(
        "route",
        (
            RouteRule(
                "ultra",
                "超高档",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(50))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    r_empty = RouteNode(
        "route",
        (
            RouteRule(
                "hit",
                "命中",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    buy_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    graph = Graph(
        (
            _n("src_main", SourceNode("source", "niulai", "main")),
            _n("src_empty", SourceNode("source", "niulai", "empty")),
            _n("r1", r1),
            _n("r2", r2_nested),
            _n("r_empty", r_empty),
            _n("u_same", SetNode("set", "union")),
            _n("i_same", SetNode("set", "intersection")),
            _n("d_same", SetNode("set", "difference")),
            _n("u_with_empties", SetNode("set", "union")),
            _n(
                "buy",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    buy_rule,
                ),
            ),
        ),
        (
            Edge("e0", "src_main", "out", "r1", "in", "data"),
            Edge("e1", "src_empty", "out", "r_empty", "in", "data"),
            Edge("e2", "r1", "tier-20", "r2", "in", "data"),
            Edge("e3", "r1", "tier-20", "u_same", "in", "data"),
            Edge("e4", "r1", "tier-10", "u_same", "in", "data"),
            Edge("e5", "r1", "tier-20", "i_same", "in", "data"),
            Edge("e6", "r1", "tier-10", "i_same", "in", "data"),
            Edge("e7", "r1", "tier-20", "d_same", "minuend", "data"),
            Edge("e8", "r1", "tier-10", "d_same", "subtrahend", "data"),
            Edge("e9", "r2", "ultra", "u_with_empties", "in", "data"),
            Edge("e10", "r_empty", "hit", "u_with_empties", "in", "data"),
            Edge("e11", "u_same", "out", "u_with_empties", "in", "data"),
            Edge("e12", "u_with_empties", "out", "buy", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "same-route-multi-set")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert all(states[nid].status == "succeeded" for nid in states)
    assert states["r1"].input_total == states["r1"].total == 3
    assert sum(port.total for port in states["r1"].ports) == (4 if independent else 3)
    trace = svc.member_trace(run.run_id, s_a)
    assert {hop.port_id for hop in trace.hops if hop.node_id == "r1"} == (
        {"tier-20", "tier-10"} if independent else {"tier-20"}
    )
    assert ("e4" in trace.edge_ids) is independent
    assert [m.subject for m in svc.members(states["u_same"].result_id).items] == [s_a, s_b]
    assert [m.subject for m in svc.members(states["i_same"].result_id).items] == ([s_a] if independent else [])
    assert [m.subject for m in svc.members(states["d_same"].result_id).items] == ([] if independent else [s_a])
    assert svc.port_members(run.run_id, "r2", "ultra").items == ()
    assert [m.subject for m in svc.port_members(run.run_id, "r2", "other").items] == [s_a]
    assert svc.port_members(run.run_id, "r_empty", "hit").items == ()
    assert [m.subject for m in svc.members(states["u_with_empties"].result_id).items] == [s_a, s_b]
    assert eval_calls == 3
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position.security for intent in intents] == [s_a, s_b]


def test_position_multipath_merge_no_share_inflation_and_distinct_units_preserved(workflow_setup) -> None:
    svc, _, _, formulas, ledger, execution, clock, _ = _position_setup(workflow_setup, 0)
    now = clock.now()
    u1 = Unit("u1", UnitConfig("单元一", 10), False, Decimal(100000), Decimal(0), 0, ())
    u2 = Unit("u2", UnitConfig("单元二", 10), False, Decimal(100000), Decimal(0), 0, ())
    ledger.units.side_effect = lambda tx, ids: tuple(u for u in (u1, u2) if u.unit_id in ids)

    sec = Security("SH", "600001")
    p_u1 = PositionKey("u1", sec)
    p_u2 = PositionKey("u2", sec)
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p_u1, 100, 100, 0, Decimal(10)),
        Position(p_u2, 300, 300, 0, Decimal(20)),
    )
    held_use = FormulaUse("held", ("持有天数",), {}, InputSpec("day", "none", False, 1))
    held_def = Definition("held", "持有天数", "持有天数:持有交易日数;", (), (Output("持有天数", "number"),))
    formulas.snapshot.side_effect = lambda tx, rid, u: FormulaSnapshot("snap-held", rid, held_def, u)
    formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    formulas.evaluate.side_effect = evaluate

    ledger.context.side_effect = lambda tx, pos, as_of, last, need_held_days=True: PositionContext(
        pos,
        Decimal(10) if pos == p_u1 else Decimal(20),
        now.date() - timedelta(days=10 if pos == p_u1 else 2),
        10 if pos == p_u1 else 2,
        None,
    )

    r_long = RouteNode(
        "route",
        (
            RouteRule(
                "r-long",
                "持有>=5日",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(5))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    r_mid = RouteNode(
        "route",
        (
            RouteRule(
                "r-mid",
                "持有>=3日",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(3))),),
                ),
            ),
        ),
        match_mode="exclusive",
        show_other=True,
    )
    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1", "u2"))),
            _n("r_long", r_long),
            _n("r_mid", r_mid),
            _n("u_merge", SetNode("set", "union")),
            _n("sell", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r_long", "in", "data"),
            Edge("e1", "pos", "out", "r_mid", "in", "data"),
            Edge("e2", "r_long", "r-long", "u_merge", "in", "data"),
            Edge("e3", "r_mid", "r-mid", "u_merge", "in", "data"),
            Edge("e4", "r_mid", "other", "u_merge", "in", "data"),
            Edge("e5", "u_merge", "out", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "multipath-pos-distinct-units")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert [
        (m.subject, [h.unit_id for h in m.holdings]) for m in svc.port_members(run.run_id, "r_long", "r-long").items
    ] == [(p_u1.security, ["u1"])]
    assert [
        (m.subject, [h.unit_id for h in m.holdings]) for m in svc.port_members(run.run_id, "r_long", "other").items
    ] == [(p_u2.security, ["u2"])]
    (merged,) = svc.members(states["u_merge"].result_id).items
    assert merged.subject == p_u1.security and merged.shares == 400
    assert [(h.unit_id, h.shares) for h in merged.holdings] == [("u1", 100), ("u2", 300)]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p_u1, p_u2]


def test_unknown_members_do_not_consume_take_slots_and_intersection_preserves_restriction(workflow_setup) -> None:
    svc, _, market, formulas, ledger, execution, clock, positions = _position_setup(workflow_setup, 4)
    now = clock.now()
    p0, p1, p2, _p3 = (p.position for p in positions)
    ma_use = FormulaUse("ma", ("均线",), {}, InputSpec("day", "none", False, 5))
    held_use = FormulaUse("held", ("持有天数",), {}, InputSpec("day", "none", False, 1))
    const_use = FormulaUse("const", ("常量",), {}, InputSpec("day", "none", False, 1))
    defs = {
        "ma": Definition("ma", "MA5", "均线:MA(C,5);", (), (Output("均线", "number"),)),
        "held": Definition("held", "持有天数", "持有天数:持有交易日数;", (), (Output("持有天数", "number"),)),
        "const": Definition("const", "纯常量", "常量:1;", (), (Output("常量", "number"),)),
    }
    formulas.snapshot.side_effect = lambda tx, rid, u: FormulaSnapshot(
        f"snap-{u.formula_id}", rid, defs[u.formula_id], u
    )
    formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    formulas.evaluate.side_effect = evaluate

    def fake_history(sec, spec, as_of, deadline):
        if sec == p0.security:
            raise Rejected(Problem("history_short", "缺 K 线", subject=sec))
        bars = tuple(
            Bar(
                now - timedelta(days=5 - idx),
                now - timedelta(days=5 - idx) + timedelta(hours=4),
                True,
                Decimal(10),
                Decimal(11),
                Decimal(9),
                Decimal(10) + idx,
                Decimal(1000),
                Decimal(10000),
            )
            for idx in range(5)
        )
        return History(sec, spec, Stamp(f"h-{sec.code}", now, None, now.date(), "行情"), bars)

    market.history.side_effect = fake_history
    ledger.context.side_effect = lambda tx, pos, as_of, last, need_held_days=True: PositionContext(
        pos, Decimal(10), now.date() - timedelta(days=10), 10 if pos == p1 else 1, None
    )

    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    r_ma = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "均线",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(ma_use, "均线"), Comparison("gt", ConstantValue(0))),)
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    r_held = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "持有",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(held_use, "持有天数"), Comparison("ge", ConstantValue(5))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    r_const = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "纯常量",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(const_use, "常量"), Comparison("gt", ConstantValue(0))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r_ma", r_ma),
            _n("take2", TakeNode("take", 2)),
            _n("sell_take", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
            _n("r_held", r_held),
            _n("r_const", r_const),
            _n("u_mixed", SetNode("set", "union")),
            _n("i_mixed", SetNode("set", "intersection")),
            _n("sell_inter", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r_ma", "in", "data"),
            Edge("e1", "r_ma", "rule-1", "take2", "in", "data"),
            Edge("e2", "take2", "out", "sell_take", "in", "data"),
            Edge("e3", "pos", "out", "r_held", "in", "data"),
            Edge("e4", "r_ma", "incomputable", "r_const", "in", "data"),
            Edge("e5", "r_held", "rule-1", "u_mixed", "in", "data"),
            Edge("e6", "r_const", "rule-1", "u_mixed", "in", "data"),
            Edge("e7", "u_mixed", "out", "i_mixed", "in", "data"),
            Edge("e8", "pos", "out", "i_mixed", "in", "data"),
            Edge("e9", "i_mixed", "out", "sell_inter", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "take-slots-and-inter-restrict")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert [m.subject for m in svc.members(states["take2"].result_id).items] == [p1.security, p2.security]
    assert [m.subject for m in svc.members(states["take2"].result_id, skipped=True).items] == [p0.security]
    inter_members = svc.members(states["i_mixed"].result_id).items
    assert [(m.subject, m.trade_restricted) for m in inter_members] == [(p0.security, True), (p1.security, False)]
    assert states["sell_inter"].status == "partial"
    assert [m.subject for m in svc.members(states["sell_inter"].result_id).items] == [p1.security]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    by_node = {
        nid: [intent.position for intent in intents if intent.node_id == nid] for nid in ("sell_take", "sell_inter")
    }
    assert by_node["sell_take"] == [p1, p2]
    assert by_node["sell_inter"] == [p1]
