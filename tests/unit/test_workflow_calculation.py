from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Literal
from unittest.mock import Mock, patch

import pytest
from tradedag_sdk.data import Bar, History, InputSpec, Quote, SecurityFacts, Stamp

from tests.unit.test_execution import Clock
from tests.unit.test_workflow_service import _finished, _ready
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    Dependencies,
    FieldRefValue,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
    Output,
    PositionContext,
)
from tradedag.kernel.types import PositionKey, Problem, Rejected, Security, Subject
from tradedag.platform.db.schema import resource_revision
from tradedag.sources.models import SourceResult
from tradedag.trading.models import Position, Unit, UnitConfig
from tradedag.workflow import engine as workflow_engine
from tradedag.workflow.collections import combine
from tradedag.workflow.graph import dump
from tradedag.workflow.models import (
    CompareCondition,
    Comparison,
    ComparisonMeasurement,
    ConditionGroup,
    Edge,
    Graph,
    Member,
    MemberHolding,
    Node,
    PositionsNode,
    Pricing,
    RouteNode,
    RouteRule,
    SetNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TradeNode,
    TradeRule,
    TradeSizing,
)
from tradedag.workflow.nodes import common as nodes_common
from tradedag.workflow.nodes import transform as nodes_transform
from tradedag.workflow.nodes.common import Evidence, RoundCache
from tradedag.workflow.nodes.route import calculate_route
from tradedag.workflow.nodes.transform import calculate_sort
from tradedag.workflow.service import WorkflowReferences

USE = FormulaUse("factor", ("out",), {}, None)
SKIP = replace(USE, formula_id="unused")
SEC = Security("SH", "600000")


def test_combine_union_auto_counts_distinct_original_strategies_and_handles_missing_snapshot():
    other = Security("SZ", "000001")
    a = Member(SEC, ("plugin/a",), (), None, None, None, None, strategy_hit_count=1)
    b = replace(a, subject=replace(SEC, name="浦发银行"), source_ids=("plugin/b",))
    b_other = Member(other, ("plugin/b",), (), None, None, None, None, strategy_hit_count=1)
    snapshots = {
        "plugin/a": frozenset({SEC}),
        "plugin/b": frozenset({SEC, other}),
        "plugin/c": frozenset(),
    }
    required = frozenset({"plugin/a", "plugin/b", "plugin/c"})
    result = combine(
        SetNode("set", "union"),
        (("in", (a,)), ("in", (a,)), ("in", (b, b_other)), ("in", ())),
        source_snapshots=snapshots,
        required_sources=required,
    )
    assert [(m.subject, m.strategy_hit_count, m.source_ids) for m in result] == [
        (SEC, 2, ("plugin/a", "plugin/b")),
        (other, 1, ("plugin/b",)),
    ]
    assert result[0].security.name == "浦发银行"

    missing_snap = combine(
        SetNode("set", "union"),
        (("in", (a,)), ("in", (b,))),
        source_snapshots={"plugin/a": frozenset({SEC})},
        required_sources=frozenset({"plugin/a", "plugin/b"}),
    )
    assert missing_snap[0].subject == SEC and missing_snap[0].strategy_hit_count is None

    unknown_only = combine(
        SetNode("set", "union"),
        (("in", (replace(a, problem=Problem("missing_input", "未知")),)), ("in", ())),
        source_snapshots=snapshots,
        required_sources=required,
    )
    assert unknown_only[0].problem is not None and unknown_only[0].strategy_hit_count is None


def test_combine_mixed_sources_deduplicates_holdings_and_preserves_difference_three_valued_roles():
    sec_a = Security("SH", "600000", "浦发银行")
    sec_b = Security("SZ", "000001", "平安银行")
    h1 = MemberHolding("u1", 300, 200, Decimal("10.50"))
    h2 = MemberHolding("u2", 500, 500, Decimal("11.00"))
    src_a = Member(sec_a, ("plugin/a",), (), None, None, None, None, strategy_hit_count=2)
    src_b = Member(sec_b, ("plugin/a",), (), None, None, None, None, strategy_hit_count=1)
    pos_a_u1 = Member(sec_a, (), (), None, None, None, 300, holdings=(h1,))
    pos_a_both = Member(sec_a, (), (), None, None, None, 800, holdings=(h1, h2))

    merged = combine(
        SetNode("set", "union"),
        (("in", (src_a,)), ("in", (pos_a_u1,)), ("in", (pos_a_both,))),
        source_snapshots={"plugin/a": frozenset({sec_a})},
        required_sources=frozenset({"plugin/a"}),
    )
    assert len(merged) == 1
    assert merged[0].subject == sec_a
    assert merged[0].holdings == (h1, h2)
    assert merged[0].shares == 800
    assert merged[0].source_ids == ("plugin/a",)

    diff = combine(
        SetNode("set", "difference"),
        (("minuend", (src_a, src_b)), ("subtrahend", (pos_a_u1,))),
    )
    assert [(m.subject, m.strategy_hit_count) for m in diff] == [(sec_b, 1)]

    unknown_sub = replace(pos_a_u1, problem=Problem("missing_input", "归属未知"))
    diff_unknown = combine(
        SetNode("set", "difference"),
        (("minuend", (src_a, src_b)), ("subtrahend", (unknown_sub,))),
    )
    by_sec = {m.subject: m for m in diff_unknown}
    assert by_sec[sec_b].problem is None
    problem_a = by_sec[sec_a].problem
    assert problem_a is not None and problem_a.code == "missing_input"
    assert by_sec[sec_a].holdings == ()

    inter = combine(
        SetNode("set", "intersection"),
        (("in", (src_a, src_b)), ("in", (pos_a_u1,))),
        source_snapshots={"plugin/a": frozenset({sec_a, sec_b})},
        required_sources=frozenset({"plugin/a"}),
    )
    assert len(inter) == 1
    assert inter[0].subject == sec_a
    assert inter[0].holdings == (h1,)
    assert inter[0].source_ids == ("plugin/a",)
    assert inter[0].strategy_hit_count == 1


def _snap(tx, r, u):
    assert resource_revision(tx) >= 0
    return FormulaSnapshot(
        r + u.formula_id, r, Definition(u.formula_id, "值", "out:1;", (), (Output("out", "number"),)), u
    )


def _n(n, c):
    return Node(n, 0, 0, True, c)


def _setup_positions(ledger, clock):
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: tuple(
        Position(PositionKey(i, SEC), 100 if i == "u1" else 200, 10, 0, Decimal(5)) for i in ids
    )
    ledger.context.side_effect = lambda tx, p, d, last, *, need_held_days: PositionContext(
        p, Decimal(5), d, 0 if need_held_days else None, last
    )


def test_set_position_identity_with_original_shares_and_live_deadlines(workflow_setup):
    svc, db, _, market, formulas, ledger, execution, clock = workflow_setup
    now = clock.now()
    _setup_positions(ledger, clock)
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), ("last",), (), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"out": float(i.current.last)}
    stamp = Stamp("q", now - timedelta(seconds=4), None, now.date(), "行情")
    market.quote.return_value = Quote(
        SEC,
        stamp,
        Decimal(7),
        None,
        None,
        None,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    c = SortNode(
        "sort",
        "weighted",
        (
            SortTerm(FormulaOutputValue(USE, "out"), "descending", 2),
            SortTerm(FormulaOutputValue(SKIP, "out"), "ascending", 0),
        ),
    )
    g = Graph(
        (
            _n("both", PositionsNode("positions", ("u1", "u2"))),
            _n("one", PositionsNode("positions", ("u1",))),
            _n("join", SetNode("set", "union")),
            _n("sort", c),
            _n(
                "sell",
                TradeNode(
                    "trade", "sell", "inherit", (), TradeSizing("all"), TradeRule(0, Pricing("counterparty", rank=1))
                ),
            ),
            _n("intersection", SetNode("set", "intersection")),
            _n("difference", SetNode("set", "difference")),
        ),
        tuple(
            Edge(str(i), a, "out", b, tp, "data")
            for i, (a, b, tp) in enumerate(
                [
                    ("both", "join", "in"),
                    ("one", "join", "in"),
                    ("join", "sort", "in"),
                    ("sort", "sell", "in"),
                    ("both", "intersection", "in"),
                    ("one", "intersection", "in"),
                    ("both", "difference", "minuend"),
                    ("one", "difference", "subtrahend"),
                ]
            )
        ),
    )
    wid, rev = _ready(svc, g)
    with db.read() as tx:
        view = WorkflowReferences()
        assert view.unit_references(tx, "u1") == (wid,)
        (ref,) = view.references(tx, "unused")
        assert (ref.revision_id, ref.node_id, ref.context) == (rev, "sort", "candidate")
    r = svc.trigger(wid, "entry", rev, "x")
    assert _finished(svc, r.run_id).status == "succeeded"
    states = {s.node_id: s for s in svc.results(r.run_id).items}
    (inter_m,) = svc.members(states["intersection"].result_id).items
    assert inter_m.subject == SEC and [(h.unit_id, h.shares) for h in inter_m.holdings] == [("u1", 100), ("u2", 200)]
    assert svc.members(states["difference"].result_id).items == ()
    (sell_m,) = svc.members(states["sell"].result_id).items
    assert (sell_m.subject, sell_m.rank, sell_m.score, sell_m.shares) == (SEC, 1, 50, 300)
    assert [(h.unit_id, h.shares, h.sellable_shares, h.cost_price) for h in sell_m.holdings] == [
        ("u1", 100, 10, Decimal(5)),
        ("u2", 200, 10, Decimal(5)),
    ]
    assert states["sell"].deadline == now + timedelta(seconds=56)
    assert states["sell"].submission_problem is None
    assert execution.plan_batch.call_count == 1
    assert formulas.evaluate.call_count == 1
    assert {s.input_id for s in states["sell"].inputs} >= {"q"}
    svc.control(wid, "archive")
    with db.read() as tx:
        assert view.unit_references(tx, "u1") == () and view.references(tx, "factor")[0].revision_id == rev


def _route_config(*conditions, combine: Literal["all", "any"] = "all", show_other: bool = True) -> RouteNode:
    return RouteNode(
        "route",
        (RouteRule("rule-1", "满足", ConditionGroup(combine, conditions)),),
        match_mode="exclusive",
        show_other=show_other,
    )


def _filters():
    config = _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(0), None)))
    return Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("first", config), _n("again", config)),
        (Edge("a", "src", "out", "first", "in", "data"), Edge("b", "first", "rule-1", "again", "in", "data")),
    )


@pytest.mark.parametrize("partial", [False, True])
def test_repeated_route_and_sort_publish_independent_results_per_round(workflow_setup, partial):
    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    other = Security("SZ", "000001")
    sources.candidates.side_effect = lambda plugin, strategy, day, deadline: SourceResult(
        plugin, strategy, day, "complete", (SEC, other), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snapshot, inputs):
        if partial and inputs.subject == other:
            raise Rejected(Problem("division_by_zero", "单股不可计算"))
        return {"out": 2 if inputs.subject == SEC else 1}

    formulas.evaluate.side_effect = evaluate
    source, first, again = _filters().nodes
    sort = SortNode("sort", "weighted", (SortTerm(FormulaOutputValue(USE, "out"), "descending", 1),))
    graph = Graph(
        (source, first, again, _n("left", sort), _n("right", sort)),
        (
            Edge("a", "src", "out", "first", "in", "data"),
            Edge("b", "src", "out", "again", "in", "data"),
            Edge("c", "first", "rule-1", "left", "in", "data"),
            Edge("d", "again", "rule-1", "right", "in", "data"),
        ),
    )
    wid, revision = _ready(svc, graph)
    with (
        patch.object(workflow_engine, "calculate_route", wraps=calculate_route) as routes,
        patch.object(nodes_transform, "rank", wraps=nodes_transform.rank) as ranks,
    ):
        for index in range(2):
            run = svc.trigger(wid, "entry", revision, str(index))
            _finished(svc, run.run_id)
            states = {state.node_id: state for state in svc.results(run.run_id).items}
            assert states["first"].result_id != states["again"].result_id
            assert states["first"].inputs == states["again"].inputs
            assert states["first"].deadline == states["again"].deadline
            for node_id in ("left", "right"):
                members = svc.port_members(run.run_id, node_id, "out").items
                assert [member.subject for member in members] == ([SEC] if partial else [SEC, other])
                assert all(member.sort_node_id == node_id for member in members)
                assert [member.rank for member in members] == list(range(1, len(members) + 1))
            if partial:
                for node_id in ("first", "again"):
                    skipped = svc.port_members(run.run_id, node_id, "rule-1", skipped=True).items
                    assert skipped[0].problem.node_id == node_id
        assert routes.call_count == ranks.call_count == (4 if partial else 2)


def test_same_sort_on_different_route_ports_does_not_share_members(workflow_setup):
    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    other = Security("SZ", "000001")
    sources.candidates.side_effect = lambda plugin, strategy, day, deadline: SourceResult(
        plugin, strategy, day, "complete", (SEC, other), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snapshot, inputs: {"out": 1 if inputs.subject == SEC else -1}
    source, first, _ = _filters().nodes
    sort = SortNode("sort", "lexicographic", (SortTerm(FormulaOutputValue(USE, "out"), "descending", 1),))
    graph = Graph(
        (source, first, _n("left", sort), _n("right", sort)),
        (
            Edge("a", "src", "out", "first", "in", "data"),
            Edge("b", "first", "rule-1", "left", "in", "data"),
            Edge("c", "first", "other", "right", "in", "data"),
        ),
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "ports")
    assert _finished(svc, run.run_id).status == "succeeded"
    assert [member.subject for member in svc.port_members(run.run_id, "left", "out").items] == [SEC]
    assert [member.subject for member in svc.port_members(run.run_id, "right", "out").items] == [other]


def test_same_snapshot_and_fixed_inputs_reused_only_within_one_round(workflow_setup):
    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "complete", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.return_value = {"out": 1}
    wid, rev = _ready(svc, _filters())
    r1 = svc.trigger(wid, "entry", rev, "1")
    assert _finished(svc, r1.run_id).status == "succeeded"
    r2 = svc.trigger(wid, "entry", rev, "2")
    assert _finished(svc, r2.run_id).status == "succeeded"
    assert formulas.evaluate.call_count == 2 and formulas.snapshot.call_count == 2
    assert svc.results(r1.run_id).items[-1].snapshot_ids != (svc.results(r2.run_id).items[-1].snapshot_ids)


@pytest.mark.parametrize("code", ["division_by_zero"])
def test_member_failure_continues_and_records_evidence(workflow_setup, code):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    bad = Security("SZ", "000001")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC, bad), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snap, i):
        if i.subject == bad:
            raise Rejected(Problem(code, "单股不可计算", line=2))
        return {"out": 1}

    formulas.evaluate.side_effect = evaluate
    wid, rev = _ready(svc, _filters())
    r = svc.trigger(wid, "entry", rev, "x")
    _finished(svc, r.run_id)
    _, partial, downstream = svc.results(r.run_id).items
    assert partial.status == downstream.status == "partial"
    assert partial.total == downstream.total == partial.skipped_total == downstream.skipped_total == 1
    assert [m.subject for m in svc.members(downstream.result_id, port_id="rule-1").items] == [SEC]
    assert svc.members(partial.result_id, port_id="other").total == 0
    skipped = svc.members(partial.result_id, port_id="rule-1", skipped=True)
    problem = skipped.items[0].problem
    assert (problem.code, problem.line, problem.subject, problem.node_id) == (
        code,
        2,
        bad,
        "first",
    )
    assert svc.members(downstream.result_id, port_id="rule-1", skipped=True).items[0].problem == problem
    assert svc.members(partial.result_id, 1, 1, port_id="rule-1", skipped=True).items == ()


def test_all_members_incomputable_publishes_route_ports_but_blocks_sort_and_trade(workflow_setup):
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = Rejected(Problem("missing_input", "缺少现价"))
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(0)))),
            ),
            _n("sort", SortNode("sort", "lexicographic", (SortTerm(FormulaOutputValue(USE, "out"), "descending", 1),))),
            _n("after_sort", TakeNode("take", 1)),
            _n(
                "buy",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(0, Pricing("counterparty", rank=1)),
                ),
            ),
        ),
        (
            Edge("e0", "src", "out", "route", "in", "data"),
            Edge("e1", "route", "rule-1", "buy", "in", "data"),
            Edge("e2", "src", "out", "sort", "in", "data"),
            Edge("e3", "sort", "out", "after_sort", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "all-missing")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}
    assert states["route"].status == "partial" and states["route"].skipped_total == 1 and states["route"].total == 0
    assert [(p.port_id, p.status, p.total, p.skipped_total) for p in states["route"].ports] == [
        ("rule-1", "partial", 0, 1),
        ("other", "partial", 0, 1),
        ("incomputable", "succeeded", 1, 0),
    ]
    assert svc.port_members(run.run_id, "route", "rule-1", skipped=True).items[0].problem.subject == SEC
    assert states["buy"].status == "not_computable"
    execution.plan_batch.assert_not_called()
    assert states["sort"].status == "not_computable" and states["sort"].skipped_total == 1
    assert states["after_sort"].status == "blocked"


@pytest.mark.parametrize("code", ["read_failed"])
def test_common_failure_does_not_deliver_computed_prefix(
    code: Literal["read_failed"],
) -> None:
    bad = Security("SZ", "000001")

    service = Mock()
    service.clock = Clock()
    service.formulas.dependencies.return_value = Dependencies((), (), (), 0)
    snapshot = FormulaSnapshot(
        "snapshot", "run", Definition("factor", "值", "out:1;", (), (Output("out", "number"),)), USE
    )
    rows = tuple(Member(s, (), (), None, None, None, None) for s in (SEC, bad))
    config = _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(0))))
    evidence = Evidence(service.clock.now() + timedelta(seconds=60))

    def evaluate(snap, inputs):
        if inputs.subject == bad:
            raise Rejected(Problem(code, "公共错误"))
        return {"out": 1}

    service.formulas.evaluate.side_effect = evaluate
    with pytest.raises(Rejected) as rejected:
        calculate_route(service, "route", config, rows, {dump(USE): snapshot}, RoundCache(), evidence, 60, lambda: None)
    assert rejected.value.problem.code == code
    assert service.formulas.evaluate.call_count == 2
    assert all(row.evaluations == () for row in rows)


@pytest.mark.parametrize("public_failure", [False, True])
def test_factor_inputs_batch_quotes_after_all_histories(public_failure: bool) -> None:
    service = Mock()
    service.clock = Clock()
    service.formulas.dependencies.return_value = Dependencies(("close",), ("last",), (), 1)
    service.formulas.evaluate.return_value = {"out": 1}
    hist_use = replace(USE, inputs=KlineInput("day", "none", False, None))
    snapshot = FormulaSnapshot(
        "snapshot", "run", Definition("factor", "值", "out:C+DYNAINFO(7);", (), (Output("out", "number"),)), hist_use
    )
    securities = (SEC, Security("SZ", "000001"))
    rows = tuple(Member(sec, (), (), None, None, None, None) for sec in securities)
    config = _route_config(CompareCondition(FormulaOutputValue(hist_use, "out"), Comparison("ge", ConstantValue(0))))
    evidence = Evidence(service.clock.now() + timedelta(seconds=60))
    collected = []

    def history(security, spec, as_of, deadline):
        collected.append(security)
        service.clock.at += timedelta(seconds=10)
        stamp = Stamp(f"h-{security.code}", service.clock.now(), None, as_of.date(), "测试历史")
        return History(security, spec, stamp, ())

    def quote_many(requested, deadline, *, fields):
        assert tuple(collected) == securities
        assert requested == securities and fields == ("last",)
        if public_failure:
            raise Rejected(Problem("read_failed", "公共读取失败"))
        stamp = Stamp("quotes", service.clock.now(), None, service.clock.now().date(), "测试报价")
        return {
            sec: Quote(
                sec,
                stamp,
                Decimal(10),
                None,
                None,
                None,
                (),
                (),
                None,
                high=None,
                volume_shares=None,
                amount=None,
                low=None,
                problems=(),
            )
            for sec in requested
        }

    service.market.history.side_effect = history
    service.market.history_many.side_effect = lambda secs, spec, as_of, deadline, *, refresh=False: {
        sec: history(sec, spec, as_of, deadline) for sec in secs
    }
    service.market.quote_many.side_effect = quote_many
    if public_failure:
        with pytest.raises(Rejected) as caught:
            calculate_route(
                service, "route", config, rows, {dump(hist_use): snapshot}, RoundCache(), evidence, 5, lambda: None
            )
        assert (caught.value.problem.node_id, caught.value.problem.formula_id) == ("route", hist_use.formula_id)
        service.formulas.evaluate.assert_not_called()
    else:
        result = calculate_route(
            service, "route", config, rows, {dump(hist_use): snapshot}, RoundCache(), evidence, 5, lambda: None
        )
        assert len(result.by_port["rule-1"]) == 2 and result.by_port["other"] == () and result.skipped == ()
        assert evidence.deadline == service.clock.now() + timedelta(seconds=5)
    service.market.quote_many.assert_called_once()
    service.market.quote.assert_not_called()


def test_partial_sort_take_sell_uses_only_valid_positions(workflow_setup):
    svc, _, _, _, formulas, ledger, execution, _ = workflow_setup
    sec2 = Security("SH", "600001")
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: (
        Position(PositionKey("u1", SEC), 100, 10, 0, Decimal(5)),
        Position(PositionKey("u2", sec2), 200, 10, 0, Decimal(5)),
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snap, inputs):
        if inputs.subject == SEC:
            raise Rejected(Problem("division_by_zero", "除数为零"))
        return {"out": 7}

    formulas.evaluate.side_effect = evaluate
    graph = Graph(
        (
            _n("positions", PositionsNode("positions", ("u1", "u2"))),
            _n("sort", SortNode("sort", "weighted", (SortTerm(FormulaOutputValue(USE, "out"), "descending", 1),))),
            _n("take", TakeNode("take", 1)),
            _n(
                "sell",
                TradeNode(
                    "trade", "sell", "inherit", (), TradeSizing("all"), TradeRule(0, Pricing("counterparty", rank=1))
                ),
            ),
        ),
        (
            Edge("a", "positions", "out", "sort", "in", "data"),
            Edge("b", "sort", "out", "take", "in", "data"),
            Edge("c", "take", "out", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "partial-sale")
    assert _finished(svc, run.run_id).status == "partial"
    states = {n.node_id: n for n in svc.results(run.run_id).items}
    (member,) = svc.members(states["sell"].result_id).items
    assert (member.subject, [h.unit_id for h in member.holdings], member.rank, member.score) == (sec2, ["u2"], 1, 50)
    assert states["sell"].skipped_total == 1
    assert states["sell"].submission_problem is None
    assert execution.plan_batch.call_count == 1


def test_snapshot_failure_rolls_back_entire_trigger(workflow_setup):
    svc, _, _, _, formulas, *_ = workflow_setup
    wid, rev = _ready(svc, _filters())
    formulas.snapshot.side_effect = Rejected(Problem("missing_input", "快照失败"))
    with pytest.raises(Rejected):
        svc.trigger(wid, "entry", rev, "retry")
    assert svc.list_runs(wid).total == 0
    formulas.snapshot.side_effect = _snap
    assert svc.trigger(wid, "entry", rev, "retry").revision_id == rev


@pytest.mark.parametrize(
    ("inner", "outer", "expected"),
    [
        ("all", "all", False),
        ("all", "any", False),
        ("any", "all", False),
        ("any", "any", True),
    ],
)
def test_multi_output_condition_combines_before_other_conditions(workflow_setup, inner, outer, expected):
    from tradedag.formula import FormulaService
    from tradedag.formula.models import FormulaUse

    svc, db, sources, market, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    formulas.save_formula(
        Definition("multi", "多输出", "甲:1;乙:-1;", (), (Output("甲", "number"), Output("乙", "number")))
    )
    selection = FormulaUse("multi", ("甲", "乙"), {}, USE.inputs)
    config = _route_config(
        ConditionGroup(
            inner,
            (
                CompareCondition(
                    FormulaOutputValue(replace(selection, outputs=("甲",)), "甲"), Comparison("ge", ConstantValue(1))
                ),
                CompareCondition(
                    FormulaOutputValue(replace(selection, outputs=("乙",)), "乙"),
                    Comparison("between", ConstantValue(-0.5), ConstantValue(0.5)),
                ),
            ),
        ),
        CompareCondition(
            FormulaOutputValue(FormulaUse("multi", ("甲",), {}, USE.inputs), "甲"), Comparison("gt", ConstantValue(2))
        ),
        combine=outer,
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("route", config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "complete", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    wid, revision = _ready(svc, graph)
    saved = next(n.config for n in svc.get_revision(wid, revision).graph.nodes if n.node_id == "route")
    assert saved == config and len(saved.rules[0].condition.items) == 2
    run = svc.trigger(wid, "entry", revision, "run")
    assert _finished(svc, run.run_id).status == "succeeded"
    state = next(s for s in svc.results(run.run_id).items if s.node_id == "route")
    assert [(p.port_id, p.total) for p in state.ports] == [
        ("rule-1", int(expected)),
        ("other", int(not expected)),
        ("incomputable", 0),
    ]
    target_port = "rule-1" if expected else "other"
    (member,) = svc.members(state.result_id, port_id=target_port).items
    expected_first = "matched" if inner == "any" else "not_matched"
    expected_second = (
        "not_evaluated" if (outer == "all" and inner == "all") or (outer == "any" and inner == "any") else "not_matched"
    )
    assert len(member.evaluations) == 1
    assert member.evaluations[0].port_id == "rule-1"
    assert member.evaluations[0].status == ("matched" if expected else "not_matched")
    assert [item.status for item in member.evaluations[0].condition.items] == [expected_first, expected_second]
    if inner == "any":
        assert [it.status for it in member.evaluations[0].condition.items[0].items] == ["matched", "not_evaluated"]
        assert member.evaluations[0].condition.items[0].items[0].measurement == ComparisonMeasurement(1.0, 1.0, None)
        assert member.evaluations[0].condition.items[0].items[1].measurement is None
    else:
        assert [it.status for it in member.evaluations[0].condition.items[0].items] == ["matched", "not_matched"]
        assert member.evaluations[0].condition.items[0].items[0].measurement == ComparisonMeasurement(1.0, 1.0, None)
        assert member.evaluations[0].condition.items[0].items[1].measurement == ComparisonMeasurement(-1.0, -0.5, 0.5)
    market.history.assert_not_called()
    market.quote.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_multi_output_range_reuses_one_snapshot_and_preserves_unknown(workflow_setup, fail):
    from unittest.mock import Mock

    from tradedag.formula import FormulaService
    from tradedag.formula.models import FormulaUse

    svc, db, sources, _, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = Mock(wraps=formulas)
    formulas.save_formula(
        Definition(
            "multi",
            "多输出",
            "甲:1;乙:1/0;" if fail else "甲:1;乙:-1;",
            (),
            (Output("甲", "number"), Output("乙", "number")),
        ),
    )
    selection = FormulaUse("multi", ("甲", "乙"), {}, USE.inputs)
    config = _route_config(
        ConditionGroup(
            "all",
            (
                CompareCondition(
                    FormulaOutputValue(replace(selection, outputs=("甲",)), "甲"), Comparison("eq", ConstantValue(1))
                ),
                CompareCondition(
                    FormulaOutputValue(replace(selection, outputs=("乙",)), "乙"),
                    Comparison("between", ConstantValue(-1), ConstantValue(0)),
                ),
            ),
        ),
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("first", config), _n("again", config)),
        (Edge("a", "src", "out", "first", "in", "data"), Edge("b", "first", "rule-1", "again", "in", "data")),
    )
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "complete", (replace(SEC, name="浦发银行"),), clock.now(), snapshot_id="source-snapshot"
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "run")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}
    assert svc.formulas.evaluate.call_count == 2
    assert svc.formulas.snapshot.call_count == 2
    if fail:
        assert states["first"].status == "partial" and states["first"].total == 0 and states["first"].skipped_total == 1
        assert states["again"].status == "partial" and states["again"].total == 0 and states["again"].skipped_total == 1
        (member,) = svc.members(states["first"].result_id, port_id="rule-1", skipped=True).items
        assert member.problem.output == "乙" and member.security.name == "浦发银行"
        assert member.evaluations[0].status == "not_computable"
        assert [it.status for it in member.evaluations[0].condition.items[0].items] == ["matched", "not_computable"]
    else:
        assert states["again"].status == "succeeded"
        (member,) = svc.members(states["again"].result_id, port_id="rule-1").items
        assert member.evaluations[0].status == "matched" and member.security.name == "浦发银行"
        assert member.evaluations[0].condition.items[0].items[0].measurement == ComparisonMeasurement(1.0, 1.0, None)
        assert member.evaluations[0].condition.items[0].items[1].measurement == ComparisonMeasurement(-1.0, -1.0, 0.0)


def test_skipped_member_with_older_quote_does_not_expire_retained_member() -> None:
    older = Security("SZ", "000001")
    service = Mock()
    service.clock = Clock()
    now = service.clock.now()
    service.formulas.dependencies.return_value = Dependencies((), ("last",), (), 0)
    snapshot = FormulaSnapshot(
        "snapshot", "run", Definition("factor", "值", "out:1;", (), (Output("out", "number"),)), USE
    )

    def make_quote(sec: Security, at):
        return Quote(
            sec,
            Stamp(f"q-{sec.code}", at, None, at.date(), "测试报价"),
            Decimal(10),
            None,
            None,
            None,
            (),
            (),
            None,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
            problems=(),
        )

    service.market.quote_many.return_value = {
        older: make_quote(older, now - timedelta(seconds=3)),
        SEC: make_quote(SEC, now),
    }
    service.market.cached_name.return_value = None

    def evaluate(snap, inputs):
        if inputs.subject == older:
            service.clock.at = now + timedelta(seconds=2)
            raise Rejected(Problem("division_by_zero", "单股除零"))
        return {"out": 1}

    service.formulas.evaluate.side_effect = evaluate
    rows = tuple(Member(sec, (), (), None, None, None, None) for sec in (older, SEC))
    config = _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(0))))
    evidence = Evidence(now + timedelta(seconds=60))

    result = calculate_route(
        service, "route", config, rows, {dump(USE): snapshot}, RoundCache(), evidence, 5, lambda: None
    )
    assert [m.subject for m in result.by_port["rule-1"]] == [SEC]
    assert result.by_port["other"] == ()
    assert [m.subject for m in result.skipped] == [older]
    assert evidence.deadline == now + timedelta(seconds=5)


def test_route_two_ports_exclusive_match_other_incomputable_and_trade_isolation(workflow_setup):
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    s_hit = Security("SH", "600001")
    s_miss = Security("SH", "600002")
    s_bad = Security("SZ", "000001")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai",
        "s",
        clock.now().date(),
        "complete",
        (s_hit, s_miss, s_bad),
        clock.now(),
        snapshot_id="source-snapshot",
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snap, inputs):
        if inputs.subject == s_bad:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return {"out": 20.0 if inputs.subject == s_hit else 5.0}

    formulas.evaluate.side_effect = evaluate
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    route_cfg = _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(10))))
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", route_cfg),
            _n(
                "buy_hit",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(1, Pricing("counterparty", rank=1)),
                ),
            ),
            _n(
                "buy_other",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u2",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(2, Pricing("counterparty", rank=1)),
                ),
            ),
        ),
        (
            Edge("e0", "src", "out", "route", "in", "data"),
            Edge("e1", "route", "rule-1", "buy_hit", "in", "data"),
            Edge("e2", "route", "other", "buy_other", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", "live", True)
    run = svc.trigger(wid, "entry", rev, "two-port-route")
    assert _finished(svc, run.run_id).status == "partial"

    states = {s.node_id: s for s in svc.results(run.run_id).items}
    route_state = states["route"]
    assert route_state.status == "partial" and route_state.total == 2 and route_state.skipped_total == 1
    assert [(p.port_id, p.total, p.skipped_total) for p in route_state.ports] == [
        ("rule-1", 1, 1),
        ("other", 1, 1),
        ("incomputable", 1, 0),
    ]
    assert [m.subject for m in svc.port_members(run.run_id, "route", "rule-1").items] == [s_hit]
    assert [m.subject for m in svc.port_members(run.run_id, "route", "other").items] == [s_miss]
    skipped = svc.port_members(run.run_id, "route", "rule-1", skipped=True).items
    assert len(skipped) == 1 and skipped[0].subject == s_bad and skipped[0].problem.code == "missing_input"

    execution.plan_batch.assert_called_once()
    batch = execution.plan_batch.call_args.args[0]
    assert [(intent.node_id, intent.position) for intent in batch.intents] == [
        ("buy_hit", PositionKey("u1", s_hit)),
        ("buy_other", PositionKey("u2", s_miss)),
    ]


def test_route_unconnected_match_port_stops_fallthrough_and_keeps_members(workflow_setup):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    s_hit = Security("SH", "600001")
    s_miss = Security("SH", "600002")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (s_hit, s_miss), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"out": 20.0 if i.subject == s_hit else 5.0}

    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(10)))),
            ),
            _n("other_take", TakeNode("take", 5)),
        ),
        (
            Edge("e0", "src", "out", "route", "in", "data"),
            Edge("e1", "route", "other", "other_take", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "unconnected-hit")
    assert _finished(svc, run.run_id).status == "succeeded"

    assert [m.subject for m in svc.port_members(run.run_id, "route", "rule-1").items] == [s_hit]
    assert [m.subject for m in svc.port_members(run.run_id, "route", "other").items] == [s_miss]
    assert [m.subject for m in svc.port_members(run.run_id, "other_take", "out").items] == [s_miss]


def test_route_empty_input_delivers_succeeded_empty_ports(workflow_setup):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(10)))),
            ),
            _n("hit_take", TakeNode("take", 5)),
            _n("other_take", TakeNode("take", 5)),
        ),
        (
            Edge("e0", "src", "out", "route", "in", "data"),
            Edge("e1", "route", "rule-1", "hit_take", "in", "data"),
            Edge("e2", "route", "other", "other_take", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "empty-input")
    assert _finished(svc, run.run_id).status == "succeeded"
    states = {s.node_id: s for s in svc.results(run.run_id).items}
    assert states["route"].status == states["hit_take"].status == states["other_take"].status == "succeeded"
    assert [(p.port_id, p.status, p.total) for p in states["route"].ports] == [
        ("rule-1", "succeeded", 0),
        ("other", "succeeded", 0),
        ("incomputable", "succeeded", 0),
    ]
    formulas.evaluate.assert_not_called()


def test_route_two_units_same_stock_judged_independently_by_own_cost(workflow_setup):
    svc, _, _, market, formulas, ledger, _, clock = workflow_setup
    now = clock.now()
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: tuple(
        Position(PositionKey(i, SEC), 100 if i == "u1" else 300, 10, 0, Decimal(8 if i == "u1" else 12)) for i in ids
    )

    def context(tx, pos: PositionKey, day, last, *, need_held_days):
        cost = Decimal(8) if pos.unit_id == "u1" else Decimal(12)
        return_pct = (last - cost) / cost * Decimal(100)
        return PositionContext(pos, cost, day, 3 if need_held_days else None, return_pct)

    ledger.context.side_effect = context
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), ("last",), ("return_pct",), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"out": float(i.position.return_pct)}
    market.quote.return_value = Quote(
        SEC,
        Stamp("q-same-stock", now, None, now.date(), "行情"),
        Decimal(10),
        None,
        None,
        None,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )

    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1", "u2"))),
            _n(
                "route",
                _route_config(CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(10)))),
            ),
            _n(
                "sell_profit",
                TradeNode(
                    "trade", "sell", "inherit", (), TradeSizing("all"), TradeRule(1, Pricing("counterparty", rank=1))
                ),
            ),
            _n(
                "sell_hold",
                TradeNode(
                    "trade", "sell", "inherit", (), TradeSizing("all"), TradeRule(2, Pricing("counterparty", rank=1))
                ),
            ),
        ),
        (
            Edge("e0", "pos", "out", "route", "in", "data"),
            Edge("e1", "route", "rule-1", "sell_profit", "in", "data"),
            Edge("e2", "route", "other", "sell_hold", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "two-units-same-stock")
    assert _finished(svc, run.run_id).status == "succeeded"

    (hit,) = svc.port_members(run.run_id, "route", "rule-1").items
    (other,) = svc.port_members(run.run_id, "route", "other").items
    assert (hit.subject, [h.unit_id for h in hit.holdings], hit.shares) == (SEC, ["u1"], 100)
    assert (other.subject, [h.unit_id for h in other.holdings], other.shares) == (SEC, ["u2"], 300)
    assert market.quote.call_count == 1
    assert formulas.evaluate.call_count == 2


@pytest.mark.parametrize(
    ("combine", "left", "right", "expected_bucket", "expected_status", "expected_items"),
    [
        ("all", "unknown", "false", "other", "not_matched", ["not_computable", "not_matched"]),
        ("any", "unknown", "true", "rule-1", "matched", ["not_computable", "matched"]),
        ("all", "true", "unknown", "skipped", "not_computable", ["matched", "not_computable"]),
        ("any", "false", "unknown", "skipped", "not_computable", ["not_matched", "not_computable"]),
        ("all", "unknown", "true", "skipped", "not_computable", ["not_computable", "matched"]),
        ("any", "unknown", "false", "skipped", "not_computable", ["not_computable", "not_matched"]),
        ("all", "unknown", "unknown", "skipped", "not_computable", ["not_computable", "not_computable"]),
        ("any", "unknown", "unknown", "skipped", "not_computable", ["not_computable", "not_computable"]),
    ],
)
@pytest.mark.parametrize("mode", ["group", "multi_output"])
def test_kleene_three_valued_logic_for_groups_and_multi_output(
    workflow_setup, mode, combine, left, right, expected_bucket, expected_status, expected_items
):
    from tradedag.formula import FormulaService

    svc, db, sources, _, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas

    def expr_for(state: str) -> str:
        if state == "true":
            return "10"
        if state == "false":
            return "1"
        return "1/0"

    if mode == "group":
        formulas.save_formula(Definition("f_left", "左项", f"out:{expr_for(left)};", (), (Output("out", "number"),)))
        formulas.save_formula(Definition("f_right", "右项", f"out:{expr_for(right)};", (), (Output("out", "number"),)))
        use_l = FormulaUse("f_left", ("out",), {}, USE.inputs)
        use_r = FormulaUse("f_right", ("out",), {}, USE.inputs)
        config = RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "规则一",
                    ConditionGroup(
                        combine,
                        (
                            CompareCondition(FormulaOutputValue(use_l, "out"), Comparison("gt", ConstantValue(5))),
                            CompareCondition(FormulaOutputValue(use_r, "out"), Comparison("gt", ConstantValue(5))),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        )
    else:
        formulas.save_formula(
            Definition(
                "f_multi",
                "多输出",
                f"甲:{expr_for(left)};乙:{expr_for(right)};",
                (),
                (Output("甲", "number"), Output("乙", "number")),
            )
        )
        use_m = FormulaUse("f_multi", ("甲", "乙"), {}, USE.inputs)
        outer_combine: Literal["all", "any"] = "any" if combine == "all" else "all"
        config = RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "规则一",
                    ConditionGroup(
                        outer_combine,
                        (
                            ConditionGroup(
                                combine,
                                (
                                    CompareCondition(
                                        FormulaOutputValue(replace(use_m, outputs=("甲",)), "甲"),
                                        Comparison("gt", ConstantValue(5)),
                                    ),
                                    CompareCondition(
                                        FormulaOutputValue(replace(use_m, outputs=("乙",)), "乙"),
                                        Comparison("gt", ConstantValue(5)),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        )

    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("route", config)),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, f"kleene-{mode}-{combine}-{left}-{right}")
    _finished(svc, run.run_id)

    hit = svc.port_members(run.run_id, "route", "rule-1").items
    other = svc.port_members(run.run_id, "route", "other").items
    skipped = svc.port_members(run.run_id, "route", "rule-1", skipped=True).items
    if expected_bucket == "rule-1":
        assert len(hit) == 1 and not other and not skipped
        member = hit[0]
    elif expected_bucket == "other":
        assert not hit and len(other) == 1 and not skipped
        member = other[0]
    else:
        assert not hit and not other and len(skipped) == 1
        member = skipped[0]
        assert member.problem is not None and member.problem.code == "division_by_zero"

    assert len(member.evaluations) == 1
    rule_eval = member.evaluations[0]
    assert rule_eval.status == expected_status
    if mode == "group":
        assert [item.status for item in rule_eval.condition.items] == expected_items
    else:
        group_eval = rule_eval.condition.items[0]
        assert group_eval.status == expected_status
        assert [it.status for it in group_eval.items] == expected_items
        assert {
            name: it.problem.code
            for name, it in zip(("甲", "乙"), group_eval.items, strict=True)
            if it.problem is not None
        } == {
            name: "division_by_zero"
            for name, status in zip(("甲", "乙"), expected_items, strict=True)
            if status == "not_computable"
        }


def test_nested_groups_and_independent_multi_output_combine_roundtrip(workflow_setup):
    from tradedag.formula import FormulaService

    svc, db, sources, _, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    formulas.save_formula(
        Definition(
            "f_multi",
            "双指标",
            "甲:1/0;乙:2;",
            (),
            (Output("甲", "number"), Output("乙", "number")),
        )
    )
    formulas.save_formula(Definition("f_backup", "备选", "out:10;", (), (Output("out", "number"),)))
    formulas.save_formula(Definition("f_gate", "门控", "out:8;", (), (Output("out", "number"),)))

    nested = ConditionGroup(
        "all",
        (
            ConditionGroup(
                "any",
                (
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(
                                    replace(FormulaUse("f_multi", ("甲", "乙"), {}, USE.inputs), outputs=("甲",)), "甲"
                                ),
                                Comparison("gt", ConstantValue(5)),
                            ),
                            CompareCondition(
                                FormulaOutputValue(
                                    replace(FormulaUse("f_multi", ("甲", "乙"), {}, USE.inputs), outputs=("乙",)), "乙"
                                ),
                                Comparison("gt", ConstantValue(5)),
                            ),
                        ),
                    ),
                    CompareCondition(
                        FormulaOutputValue(FormulaUse("f_backup", ("out",), {}, USE.inputs), "out"),
                        Comparison("ge", ConstantValue(10)),
                    ),
                ),
            ),
            CompareCondition(
                FormulaOutputValue(FormulaUse("f_gate", ("out",), {}, USE.inputs), "out"),
                Comparison("ge", ConstantValue(8)),
            ),
        ),
    )
    config = RouteNode("route", (RouteRule("rule-1", "嵌套命中", nested),), match_mode="exclusive")
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("route", config)),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    wid, rev = _ready(svc, graph)
    saved_cfg = next(n.config for n in svc.get_revision(wid, rev).graph.nodes if n.node_id == "route")
    assert saved_cfg == config

    run = svc.trigger(wid, "entry", rev, "nested-roundtrip")
    assert _finished(svc, run.run_id).status == "succeeded"
    (member,) = svc.port_members(run.run_id, "route", "rule-1").items
    assert member.evaluations[0].status == "matched"
    root_eval = member.evaluations[0].condition
    assert root_eval.combine == "all" and root_eval.status == "matched"
    inner_eval = root_eval.items[0]
    assert inner_eval.kind == "group" and inner_eval.combine == "any" and inner_eval.status == "matched"
    assert inner_eval.items[0].status == "not_matched"
    assert [it.status for it in inner_eval.items[0].items] == ["not_computable", "not_matched"]
    assert inner_eval.items[1].status == "matched"
    assert root_eval.items[1].status == "matched"


def test_short_circuit_skips_expensive_market_data_fetches_and_marks_not_evaluated(workflow_setup):
    from tradedag_sdk.data import Bar

    svc, _, sources, market, formulas, _, _, clock = workflow_setup
    now = clock.now()
    s_short = Security("SH", "600001")
    s_need = Security("SH", "600002")

    use_cheap = FormulaUse("cheap", ("out",), {}, None)
    use_expensive = FormulaUse("expensive", ("out",), {}, KlineInput("day", "none", False, None))

    formulas.snapshot.side_effect = _snap

    def deps(definition, use):
        if use.formula_id == "cheap":
            return Dependencies((), (), (), 0)
        return Dependencies(("close",), ("last",), (), 60, ("circulating_shares",))

    formulas.dependencies.side_effect = deps

    def evaluate(snap, inputs):
        if snap.use.formula_id == "cheap":
            return {"out": 1.0 if inputs.subject == s_short else 20.0}
        return {"out": 30.0}

    formulas.evaluate.side_effect = evaluate

    market.history.side_effect = lambda sec, spec, at, deadline: History(
        sec,
        spec,
        Stamp(f"h-{sec.code}", now, None, now.date(), "历史"),
        (
            Bar(
                now - timedelta(days=1),
                now,
                True,
                Decimal(10),
                Decimal(11),
                Decimal(9),
                Decimal(10),
                Decimal(1000),
                Decimal(10000),
            ),
        ),
    )
    market.quote_many.side_effect = lambda secs, deadline, *, fields=(): {
        sec: Quote(
            sec,
            Stamp(f"q-{sec.code}", now, None, now.date(), "现价"),
            Decimal(10),
            None,
            None,
            None,
            (),
            (),
            None,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
            problems=(),
        )
        for sec in secs
    }
    from tradedag_sdk.data import SecurityFacts

    market.facts_many.side_effect = lambda secs, deadline, *, fields=(): {
        sec: SecurityFacts(
            replace(sec, name=f"股{sec.code}"),
            Stamp(f"f-{sec.code}", now, None, now.date(), "事实"),
            True,
            False,
            False,
            circulating_shares=Decimal(1000000),
        )
        for sec in secs
    }

    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s_short,), now, snapshot_id="snap-only-short"
    )
    config_all = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "合取短路",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(FormulaOutputValue(use_cheap, "out"), Comparison("ge", ConstantValue(10))),
                        CompareCondition(FormulaOutputValue(use_expensive, "out"), Comparison("ge", ConstantValue(10))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    wid, rev = _ready(
        svc,
        Graph(
            (_n("src", SourceNode("source", "niulai", "s")), _n("route", config_all)),
            (Edge("e0", "src", "out", "route", "in", "data"),),
        ),
    )
    run1 = svc.trigger(wid, "entry", rev, "all-short")
    assert _finished(svc, run1.run_id).status == "succeeded"
    market.history.assert_not_called()
    market.quote_many.assert_not_called()
    market.facts_many.assert_not_called()
    (m_short,) = svc.port_members(run1.run_id, "route", "other").items
    assert m_short.evaluations[0].status == "not_matched"
    assert [it.status for it in m_short.evaluations[0].condition.items] == ["not_matched", "not_evaluated"]
    assert m_short.evaluations[0].condition.items[1].measurement is None

    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s_short, s_need), now, snapshot_id="snap-mixed"
    )
    run2 = svc.trigger(wid, "entry", rev, "mixed-short")
    assert _finished(svc, run2.run_id).status == "succeeded"
    assert [call.args[0] for call in market.history.call_args_list] == [s_need]
    assert [call.args[0] for call in market.quote_many.call_args_list] == [(s_need,)]
    assert [call.args[0] for call in market.facts_many.call_args_list] == [(s_need,)]
    (m_hit,) = svc.port_members(run2.run_id, "route", "rule-1").items
    (m_other,) = svc.port_members(run2.run_id, "route", "other").items
    assert m_hit.subject == s_need
    assert [it.status for it in m_hit.evaluations[0].condition.items] == ["matched", "matched"]
    assert m_other.subject == s_short
    assert [it.status for it in m_other.evaluations[0].condition.items] == ["not_matched", "not_evaluated"]
    assert m_other.evaluations[0].condition.items[1].measurement is None

    market.history.reset_mock()
    market.quote_many.reset_mock()
    market.facts_many.reset_mock()
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s_need,), now, snapshot_id="snap-any-short"
    )
    config_any = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "析取短路",
                ConditionGroup(
                    "any",
                    (
                        CompareCondition(FormulaOutputValue(use_cheap, "out"), Comparison("ge", ConstantValue(10))),
                        CompareCondition(FormulaOutputValue(use_expensive, "out"), Comparison("ge", ConstantValue(10))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    wid_any, rev_any = _ready(
        svc,
        Graph(
            (_n("src", SourceNode("source", "niulai", "s")), _n("route", config_any)),
            (Edge("e0", "src", "out", "route", "in", "data"),),
        ),
    )
    run3 = svc.trigger(wid_any, "entry", rev_any, "any-short")
    assert _finished(svc, run3.run_id).status == "succeeded"
    market.history.assert_not_called()
    market.quote_many.assert_not_called()
    market.facts_many.assert_not_called()
    (m_any,) = svc.port_members(run3.run_id, "route", "rule-1").items
    assert [it.status for it in m_any.evaluations[0].condition.items] == ["matched", "not_evaluated"]


def test_high_priority_unknown_stops_lower_rules_while_other_members_continue(workflow_setup):
    svc, _, sources, market, formulas, _, _, clock = workflow_setup
    now = clock.now()
    s_unknown = Security("SH", "600001")
    s_rule2 = Security("SH", "600002")
    s_other = Security("SZ", "000001")

    use_r1 = FormulaUse("r1", ("out",), {}, USE.inputs)
    use_r2 = FormulaUse("r2", ("out",), {}, USE.inputs)

    formulas.snapshot.side_effect = _snap
    formulas.dependencies.side_effect = lambda d, u: (
        Dependencies((), (), (), 0) if u.formula_id == "r1" else Dependencies((), ("last",), (), 0)
    )

    def evaluate(snap, inputs):
        if snap.use.formula_id == "r1":
            if inputs.subject == s_unknown:
                raise Rejected(Problem("warmup_short", "历史窗口不足"))
            return {"out": 5.0}
        return {"out": 100.0 if inputs.subject in (s_unknown, s_rule2) else 1.0}

    formulas.evaluate.side_effect = evaluate
    market.quote_many.side_effect = lambda secs, deadline, *, fields=(): {
        sec: Quote(
            sec,
            Stamp(f"q-{sec.code}", now, None, now.date(), "现价"),
            Decimal(10),
            None,
            None,
            None,
            (),
            (),
            None,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
            problems=(),
        )
        for sec in secs
    }
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s_unknown, s_rule2, s_other), now, snapshot_id="snap-multi-rule"
    )
    config = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "一档",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use_r1, "out"), Comparison("ge", ConstantValue(20))),)
                ),
            ),
            RouteRule(
                "rule-2",
                "二档",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(use_r2, "out"), Comparison("ge", ConstantValue(10))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    wid, rev = _ready(
        svc,
        Graph(
            (_n("src", SourceNode("source", "niulai", "s")), _n("route", config)),
            (Edge("e0", "src", "out", "route", "in", "data"),),
        ),
    )
    run = svc.trigger(wid, "entry", rev, "high-priority-unknown")
    assert _finished(svc, run.run_id).status == "partial"

    assert [call.args[0] for call in market.quote_many.call_args_list] == [(s_rule2, s_other)]

    assert svc.port_members(run.run_id, "route", "rule-1").items == ()
    (m_r2,) = svc.port_members(run.run_id, "route", "rule-2").items
    (m_other,) = svc.port_members(run.run_id, "route", "other").items
    (m_unk,) = svc.port_members(run.run_id, "route", "rule-1", skipped=True).items

    assert m_unk.subject == s_unknown and m_unk.problem.code == "warmup_short"
    assert [(ev.port_id, ev.status) for ev in m_unk.evaluations] == [
        ("rule-1", "not_computable"),
        ("rule-2", "not_evaluated"),
    ]
    assert m_unk.evaluations[1].condition.items[0].status == "not_evaluated"

    assert m_r2.subject == s_rule2
    assert [(ev.port_id, ev.status) for ev in m_r2.evaluations] == [
        ("rule-1", "not_matched"),
        ("rule-2", "matched"),
    ]

    assert m_other.subject == s_other
    assert [(ev.port_id, ev.status) for ev in m_other.evaluations] == [
        ("rule-1", "not_matched"),
        ("rule-2", "not_matched"),
    ]


def test_multi_output_short_circuit_skips_expensive_second_output_fetch(workflow_setup):
    from tradedag.formula import FormulaService

    svc, db, sources, market, _, _, _, clock = workflow_setup
    now = clock.now()
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    formulas.save_formula(
        Definition(
            "multi_lazy",
            "延迟多输出",
            "甲:1;乙:CONST(MA(C,60))+DYNAINFO(7);",
            (),
            (Output("甲", "number"), Output("乙", "number")),
        )
    )
    use_m_a = FormulaUse("multi_lazy", ("甲",), {}, None)
    use_m_b = FormulaUse("multi_lazy", ("乙",), {}, KlineInput("day", "none", False, None))
    config = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "多输出短路",
                ConditionGroup(
                    "all",
                    (
                        ConditionGroup(
                            "all",
                            (
                                CompareCondition(
                                    FormulaOutputValue(use_m_a, "甲"),
                                    Comparison("ge", ConstantValue(10)),
                                ),
                                CompareCondition(
                                    FormulaOutputValue(use_m_b, "乙"),
                                    Comparison("ge", ConstantValue(0)),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (SEC,), now, snapshot_id="snap-multi-lazy"
    )
    wid, rev = _ready(
        svc,
        Graph(
            (_n("src", SourceNode("source", "niulai", "s")), _n("route", config)),
            (Edge("e0", "src", "out", "route", "in", "data"),),
        ),
    )
    run = svc.trigger(wid, "entry", rev, "multi-lazy-short")
    assert _finished(svc, run.run_id).status == "succeeded"
    market.history.assert_not_called()
    market.quote_many.assert_not_called()
    market.quote.assert_not_called()
    (member,) = svc.port_members(run.run_id, "route", "other").items
    group_eval = member.evaluations[0].condition.items[0]
    assert group_eval.status == "not_matched"
    assert [it.status for it in group_eval.items] == ["not_matched", "not_evaluated"]
    assert group_eval.items[0].measurement == ComparisonMeasurement(1.0, 10.0, None)
    assert group_eval.items[1].measurement is None


def test_multi_rule_priority_reorder_preserves_port_edges_and_disconnected_no_fallthrough(disk_workflow_setup):
    svc, _, _, market, formulas, ledger, _, clock = disk_workflow_setup
    now = clock.now()
    s25 = Security("SH", "600025")
    s15 = Security("SH", "600015")
    s05 = Security("SH", "600005")
    p25 = PositionKey("u1", s25)
    p15 = PositionKey("u1", s15)
    p05 = PositionKey("u1", s05)

    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p25, 100, 100, 0, Decimal("10.00")),
        Position(p15, 200, 200, 0, Decimal("10.00")),
        Position(p05, 300, 300, 0, Decimal("10.00")),
    )
    prices = {s25: Decimal("12.50"), s15: Decimal("11.50"), s05: Decimal("10.50")}
    ledger.context.side_effect = lambda tx, p, d, last, *, need_held_days: PositionContext(
        p,
        Decimal("10.00"),
        d,
        None,
        (last - Decimal("10.00")) / Decimal("10.00") * Decimal(100),
    )
    market.quote.side_effect = lambda sec, deadline: Quote(
        sec,
        Stamp(f"q-{sec.code}", now, None, now.date(), "行情"),
        prices[sec],
        None,
        None,
        None,
        (),
        (),
        None,
        high=None,
        volume_shares=None,
        amount=None,
        low=None,
        problems=(),
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), ("last",), ("return_pct",), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"out": float(i.position.return_pct)}

    rule_20 = RouteRule(
        "tier-20",
        "高收益止盈",
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(20.0))),)
        ),
        custom_name=True,
    )
    rule_10 = RouteRule(
        "tier-10",
        "收益率 ≥ 10",
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(USE, "out"), Comparison("ge", ConstantValue(10.0))),)
        ),
        custom_name=False,
    )

    g1 = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("route", RouteNode("route", (rule_20, rule_10), match_mode="exclusive", show_other=False)),
            _n("take_20", TakeNode("take", 5)),
            _n("take_10", TakeNode("take", 5)),
        ),
        (
            Edge("e0", "pos", "out", "route", "in", "data"),
            Edge("e1", "route", "tier-20", "take_20", "in", "data"),
            Edge("e2", "route", "tier-10", "take_10", "in", "data"),
        ),
    )
    wid, rev1 = _ready(svc, g1)
    reopened = svc.get_revision(wid, rev1)
    reopened_route = next(n.config for n in reopened.graph.nodes if n.node_id == "route")
    assert isinstance(reopened_route, RouteNode)
    assert reopened_route.show_other is False
    assert [(r.port_id, r.name, r.custom_name) for r in reopened_route.rules] == [
        ("tier-20", "高收益止盈", True),
        ("tier-10", "收益率 ≥ 10", False),
    ]

    run1 = svc.trigger(wid, "entry", rev1, "multi-tier-order-1")
    assert _finished(svc, run1.run_id).status == "succeeded"
    assert [m.subject for m in svc.port_members(run1.run_id, "route", "tier-20").items] == [p25.security]
    assert [m.subject for m in svc.port_members(run1.run_id, "route", "tier-10").items] == [p15.security]
    assert [m.subject for m in svc.port_members(run1.run_id, "route", "other").items] == [p05.security]
    assert [m.subject for m in svc.port_members(run1.run_id, "take_20", "out").items] == [p25.security]
    assert [m.subject for m in svc.port_members(run1.run_id, "take_10", "out").items] == [p15.security]

    g2 = Graph(
        (
            reopened.graph.nodes[0],
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("route", RouteNode("route", (rule_10, rule_20), match_mode="exclusive", show_other=False)),
            _n("take_20", TakeNode("take", 5)),
            _n("take_10", TakeNode("take", 5)),
        ),
        reopened.graph.edges,
    )
    rev2 = svc.save(wid, rev1, g2).revision_id
    run2 = svc.trigger(wid, "entry", rev2, "multi-tier-reordered")
    assert _finished(svc, run2.run_id).status == "succeeded"
    assert [m.subject for m in svc.port_members(run2.run_id, "route", "tier-10").items] == [p15.security, p25.security]
    assert [m.subject for m in svc.port_members(run2.run_id, "route", "tier-20").items] == []
    assert [m.subject for m in svc.port_members(run2.run_id, "route", "other").items] == [p05.security]
    assert [m.subject for m in svc.port_members(run2.run_id, "take_10", "out").items] == [p15.security, p25.security]
    assert [m.subject for m in svc.port_members(run2.run_id, "take_20", "out").items] == []

    g3 = Graph(
        (
            reopened.graph.nodes[0],
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("route", RouteNode("route", (rule_20, rule_10), match_mode="exclusive", show_other=True)),
            _n("take_10", TakeNode("take", 5)),
        ),
        tuple(e for e in reopened.graph.edges if e.source_port_id != "tier-20"),
    )
    rev3 = svc.save(wid, rev2, g3).revision_id
    run3 = svc.trigger(wid, "entry", rev3, "multi-tier-disconnected-first")
    assert _finished(svc, run3.run_id).status == "succeeded"
    assert [m.subject for m in svc.port_members(run3.run_id, "route", "tier-20").items] == [p25.security]
    assert [m.subject for m in svc.port_members(run3.run_id, "route", "tier-10").items] == [p15.security]
    assert [m.subject for m in svc.port_members(run3.run_id, "route", "other").items] == [p05.security]
    assert [m.subject for m in svc.port_members(run3.run_id, "take_10", "out").items] == [p15.security]


def test_cross_factor_and_same_formula_different_params_comparison_with_frozen_snapshot(workflow_setup):
    from tradedag_sdk.data import Bar

    from tradedag.formula import FormulaService
    from tradedag.formula.models import Parameter

    svc, db, sources, market, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    now = clock.now()

    ma_def = Definition(
        "ma_custom",
        "均线",
        "均线:MA(C,N);",
        (Parameter("N", "integer", 5, 1, 120),),
        (Output("均线", "number"),),
    )
    close_def = Definition(
        "close_custom",
        "收盘价",
        "收盘:C;",
        (),
        (Output("收盘", "number"),),
    )
    formulas.save_formula(ma_def)
    formulas.save_formula(close_def)

    spec = KlineInput("day", "none", False, None)
    ma2 = FormulaUse("ma_custom", ("均线",), {"N": ConstantValue(2)}, spec)
    ma4 = FormulaUse("ma_custom", ("均线",), {"N": ConstantValue(4)}, spec)
    close_use = FormulaUse("close_custom", ("收盘",), {}, spec)

    route_cfg = RouteNode(
        "route",
        (
            RouteRule(
                "golden",
                "短均大于长均",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FormulaOutputValue(ma2, "均线"), Comparison("gt", FormulaOutputValue(ma4, "均线"))
                        ),
                    ),
                ),
            ),
            RouteRule(
                "band",
                "收盘落入均线区间",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FormulaOutputValue(close_use, "收盘"),
                            Comparison("between", FormulaOutputValue(ma2, "均线"), FormulaOutputValue(ma4, "均线")),
                        ),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("route", route_cfg)),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    wid, rev = _ready(svc, graph)

    reopened = svc.get_revision(wid, rev)
    reopened_route = next(n.config for n in reopened.graph.nodes if n.node_id == "route")
    assert isinstance(reopened_route, RouteNode)
    rule1_cond = reopened_route.rules[0].condition.items[0]
    assert isinstance(rule1_cond, CompareCondition)
    assert isinstance(rule1_cond.left, FormulaOutputValue) and rule1_cond.left.use.parameters == {"N": ConstantValue(2)}
    assert isinstance(rule1_cond.comparison.threshold, FormulaOutputValue)
    assert rule1_cond.comparison.threshold.use.parameters == {"N": ConstantValue(4)}

    s_a = Security("SH", "600001")
    s_b = Security("SH", "600002")
    s_c = Security("SH", "600003")
    s_d = Security("SH", "600004")
    bars_by_code = {
        "600001": [10, 11, 12, 14],
        "600002": [16, 14, 12, 12],
        "600003": [20, 18, 16, 10],
        "600004": [10, 11, 12],
    }

    def fake_history(sec, in_spec, as_of, deadline):
        closes = bars_by_code[sec.code]
        bars = tuple(
            Bar(
                now - timedelta(days=len(closes) - idx),
                now - timedelta(days=len(closes) - idx) + timedelta(hours=4),
                True,
                Decimal(c),
                Decimal(c),
                Decimal(c),
                Decimal(c),
                Decimal(1000),
                Decimal(10000),
            )
            for idx, c in enumerate(closes)
        )
        return History(sec, in_spec, Stamp(f"h-{sec.code}", now, None, now.date(), "行情"), bars)

    market.history.side_effect = fake_history
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s_a, s_b, s_c, s_d), now, snapshot_id="src-snap"
    )

    run = svc.trigger(wid, "entry", rev, "cross-factor-run")
    assert _finished(svc, run.run_id).status == "partial"

    golden = svc.port_members(run.run_id, "route", "golden").items
    band = svc.port_members(run.run_id, "route", "band").items
    other = svc.port_members(run.run_id, "route", "other").items
    incomp = svc.port_members(run.run_id, "route", "incomputable").items

    assert [m.subject for m in golden] == [s_a]
    assert [m.subject for m in band] == [s_b]
    assert [m.subject for m in other] == [s_c]
    assert [m.subject for m in incomp] == [s_d]

    assert golden[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(13.0, 11.75, None)
    assert band[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(12.0, 13.5, None)
    assert band[0].evaluations[1].condition.items[0].measurement == ComparisonMeasurement(12.0, 12.0, 13.5)
    assert other[0].evaluations[1].condition.items[0].measurement == ComparisonMeasurement(10.0, 13.0, 16.0)
    assert incomp[0].problem is not None and incomp[0].problem.code == "history_short"
    assert incomp[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(11.5, None, None)

    formulas.save_formula(replace(ma_def, text="均线:MA(C,N)+100;"))
    result_state = next(r for r in svc.results(run.run_id).items if r.node_id == "route")
    assert len(result_state.snapshot_ids) == 3
    for sid in result_state.snapshot_ids:
        snap = formulas.get_snapshot(sid)
        if snap.use.formula_id == "ma_custom":
            assert snap.definition.text == "均线:MA(C,N);"
    golden_after = svc.port_members(run.run_id, "route", "golden").items
    assert golden_after[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(13.0, 11.75, None)


def test_between_inverted_runtime_bounds_and_missing_upper_bound(workflow_setup):
    from tradedag.formula import FormulaService

    svc, db, sources, _, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas

    formulas.save_formula(Definition("f_val", "值", "值:12;", (), (Output("值", "number"),)))
    formulas.save_formula(Definition("f_lo", "下限", "值:15;", (), (Output("值", "number"),)))
    formulas.save_formula(Definition("f_hi", "上限", "值:10;", (), (Output("值", "number"),)))
    formulas.save_formula(Definition("f_bad", "缺上限", "值:1/0;", (), (Output("值", "number"),)))

    inv_cond = CompareCondition(
        FormulaOutputValue(FormulaUse("f_val", ("值",), {}, None), "值"),
        Comparison(
            "between",
            FormulaOutputValue(FormulaUse("f_lo", ("值",), {}, None), "值"),
            FormulaOutputValue(FormulaUse("f_hi", ("值",), {}, None), "值"),
        ),
    )
    bad_upper_cond = CompareCondition(
        FormulaOutputValue(FormulaUse("f_val", ("值",), {}, None), "值"),
        Comparison(
            "between",
            ConstantValue(10),
            FormulaOutputValue(FormulaUse("f_bad", ("值",), {}, None), "值"),
        ),
    )
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC,), clock.now(), snapshot_id="s-snap"
    )

    g1 = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                RouteNode(
                    "route", (RouteRule("r1", "倒挂区间", ConditionGroup("all", (inv_cond,))),), match_mode="exclusive"
                ),
            ),
        ),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    wid1, rev1 = _ready(svc, g1)
    run1 = svc.trigger(wid1, "entry", rev1, "inv-bounds")
    assert _finished(svc, run1.run_id).status == "succeeded"
    other1 = svc.port_members(run1.run_id, "route", "other").items
    assert len(other1) == 1
    assert other1[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(12.0, 15.0, 10.0)

    g2 = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                RouteNode(
                    "route",
                    (RouteRule("r1", "坏上限", ConditionGroup("all", (bad_upper_cond,))),),
                    match_mode="exclusive",
                    show_incomputable=True,
                ),
            ),
        ),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    wid2, rev2 = _ready(svc, g2)
    run2 = svc.trigger(wid2, "entry", rev2, "bad-upper")
    assert _finished(svc, run2.run_id).status == "partial"
    assert svc.port_members(run2.run_id, "route", "r1").items == ()
    assert svc.port_members(run2.run_id, "route", "other").items == ()
    incomp2 = svc.port_members(run2.run_id, "route", "incomputable").items
    assert len(incomp2) == 1
    assert incomp2[0].problem is not None and incomp2[0].problem.code == "division_by_zero"
    assert incomp2[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(12.0, 10.0, None)


def test_invalid_operand_reference_or_compile_error_blocks_save_and_start(workflow_setup):
    from tradedag.formula import FormulaService
    from tradedag.formula._sql import FormulaStore

    svc, db, _, _, _, _, _, _ = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas

    formulas.save_formula(Definition("f_left", "左", "值:10;", (), (Output("值", "number"),)))
    formulas.save_formula(Definition("f_right", "右", "值:5;", (), (Output("值", "number"),)))

    bad_graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "r1",
                            "坏引用",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FormulaOutputValue(FormulaUse("f_left", ("值",), {}, None), "值"),
                                        Comparison(
                                            "gt",
                                            FormulaOutputValue(FormulaUse("missing_formula", ("值",), {}, None), "值"),
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    ),
                    match_mode="exclusive",
                ),
            ),
        ),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    w = svc.create("校验坏引用")
    with pytest.raises(Rejected) as caught_save:
        svc.save(w.workflow_id, w.revision_id, bad_graph)
    assert caught_save.value.problem.code == "not_found"

    good_graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "route",
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "r1",
                            "有效引用",
                            ConditionGroup(
                                "all",
                                (
                                    CompareCondition(
                                        FormulaOutputValue(FormulaUse("f_left", ("值",), {}, None), "值"),
                                        Comparison(
                                            "gt",
                                            FormulaOutputValue(FormulaUse("f_right", ("值",), {}, None), "值"),
                                        ),
                                    ),
                                ),
                            ),
                        ),
                    ),
                    match_mode="exclusive",
                ),
            ),
        ),
        (Edge("e0", "src", "out", "route", "in", "data"),),
    )
    wid, rev = _ready(svc, good_graph)
    broken_def = Definition("f_right", "右", "值:1 + * 2;", (), (Output("值", "number"),))
    with db.write() as tx:
        FormulaStore().save_definition(tx, broken_def)

    with pytest.raises(Rejected) as caught_start:
        svc.trigger(wid, "entry", rev, "broken-compile-start")
    assert caught_start.value.problem.node_id == "route"


def test_constant_vs_constant_cannot_lift_trade_restriction_at_runtime(workflow_setup):
    from tradedag.formula import FormulaService

    svc, db, _, market, _, ledger, execution, _ = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas

    s0 = Security("SH", "600001")
    s1 = Security("SH", "600002")
    p0 = PositionKey("u1", s0)
    p1 = PositionKey("u1", s1)
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p0, 100, 10, 0, Decimal(5)),
        Position(p1, 100, 10, 0, Decimal(5)),
    )
    ledger.context.side_effect = lambda tx, p, d, last, *, need_held_days: PositionContext(
        p, Decimal(5), d, 10 if p == p0 else 2, last
    )
    market.history.side_effect = lambda sec, spec, as_of, deadline: (_ for _ in ()).throw(
        Rejected(Problem("history_short", "短历史", subject=sec))
    )

    formulas.save_formula(Definition("f_ma", "均线", "均线:MA(C,20);", (), (Output("均线", "number"),)))
    formulas.save_formula(Definition("f_held", "持有天数", "天数:持有交易日数;", (), (Output("天数", "number"),)))

    ma_use = FormulaUse("f_ma", ("均线",), {}, KlineInput("day", "none", False, None))
    held_use = FormulaUse("f_held", ("天数",), {}, None)

    route_main = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "均线过滤",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(ma_use, "均线"), Comparison("gt", ConstantValue(0))),)
                ),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    route_const = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "纯常量",
                ConditionGroup("all", (CompareCondition(ConstantValue(10), Comparison("gt", ConstantValue(5))),)),
            ),
        ),
        match_mode="exclusive",
    )
    route_held = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "持有满5天",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOutputValue(held_use, "天数"), Comparison("ge", ConstantValue(5))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r_main", route_main),
            _n("r_const", route_const),
            _n("r_held", route_held),
            _n("u", SetNode("set", "union")),
            _n("sell", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r_main", "in", "data"),
            Edge("e1", "r_main", "incomputable", "r_const", "in", "data"),
            Edge("e2", "pos", "out", "r_held", "in", "data"),
            Edge("e3", "r_const", "r1", "u", "in", "data"),
            Edge("e4", "r_held", "r1", "u", "in", "data"),
            Edge("e5", "u", "out", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph, authorized=True)
    run = svc.trigger(wid, "entry", rev, "const-vs-const-runtime")
    _finished(svc, run.run_id)

    const_members = svc.port_members(run.run_id, "r_const", "r1").items
    assert len(const_members) == 2
    assert all(m.trade_restricted for m in const_members)
    assert const_members[0].evaluations[0].condition.items[0].measurement == ComparisonMeasurement(10.0, 5.0, None)

    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [it.position for it in intents] == [p0]


@pytest.mark.parametrize("reverse", [False, True])
def test_independent_route_keeps_unknowns_local_and_traces_all_reasons(workflow_setup, reverse):
    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    only_unknown = Security("SZ", "000001")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", (SEC, only_unknown), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snapshot, inputs):
        if snapshot.use.formula_id != USE.formula_id:
            raise Rejected(Problem("division_by_zero", snapshot.use.formula_id))
        return {"out": 1 if inputs.subject == SEC else 0}

    formulas.evaluate.side_effect = evaluate

    def rule(port_id, use, threshold):
        condition = CompareCondition(FormulaOutputValue(use, "out"), Comparison("ge", ConstantValue(threshold)))
        return RouteRule(port_id, port_id, ConditionGroup("all", (condition,)))

    rules = (rule("a", USE, 1), rule("b", SKIP, 1), rule("c", USE, 2), rule("d", replace(USE, formula_id="bad"), 1))
    route = RouteNode("route", rules[::-1] if reverse else rules, match_mode="independent")
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", route),
            _n("ab", SetNode("set", "difference")),
            _n("ac", SetNode("set", "difference")),
        ),
        (
            Edge("src", "src", "out", "route", "in", "data"),
            Edge("ab1", "route", "a", "ab", "minuend", "data"),
            Edge("ab2", "route", "b", "ab", "subtrahend", "data"),
            Edge("ac1", "route", "a", "ac", "minuend", "data"),
            Edge("ac2", "route", "c", "ac", "subtrahend", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run_id = svc.trigger(wid, "entry", rev, "independent").run_id
    _finished(svc, run_id)
    states = {state.node_id: state for state in svc.results(run_id).items}
    assert [(port.total, port.skipped_total) for port in states["route"].ports if port.port_id == "other"] == [(0, 1)]
    assert svc.port_members(run_id, "route", "other", skipped=True).items[0].subject == only_unknown
    assert svc.port_members(run_id, "route", "d", skipped=True).items[0].problem.message == "bad"
    assert svc.port_members(run_id, "route", "b", skipped=True).items[0].problem.message == "unused"
    assert svc.members(states["ab"].result_id, skipped=True).items[0].subject == SEC
    assert svc.members(states["ac"].result_id).items[0].subject == SEC
    hops = {hop.port_id: hop for hop in svc.member_trace(run_id, SEC).hops if hop.node_id == "route"}
    assert set(hops) == {"a", "incomputable"}
    assert hops["a"].problem is None and not hops["a"].trade_restricted
    assert hops["incomputable"].trade_restricted
    assert {ev.port_id: ev.condition.problem.message for ev in hops["a"].evaluations if ev.condition.problem} == {
        "b": "unused",
        "d": "bad",
    }
    assert all(hop.stop_reason is None for hop in hops.values())


def test_route_input_total_matched_port_stop_reason_and_empty_input(workflow_setup):
    from tradedag_sdk.data import Bar

    from tradedag.formula import FormulaService

    svc, db, sources, market, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    now = clock.now()

    formulas.save_formula(Definition("f_close", "收盘价", "价:C;", (), (Output("价", "number"),)))
    formulas.save_formula(Definition("f_ma4", "四日均线", "均:MA(C,4);", (), (Output("均", "number"),)))
    kline = KlineInput("day", "none", False, None)
    close_op = FormulaOutputValue(FormulaUse("f_close", ("价",), {}, kline), "价")
    ma4_op = FormulaOutputValue(FormulaUse("f_ma4", ("均",), {}, kline), "均")

    s_hit1 = Security("SH", "600001")
    s_hit2 = Security("SH", "600002")
    s_other = Security("SH", "600003")
    s_inc = Security("SH", "600004")
    bars_by_code = {
        "600001": [20, 22, 24, 25],
        "600002": [12, 13, 14, 15],
        "600003": [5, 5, 5, 5],
        "600004": [8, 8],
    }

    def fake_history(sec, in_spec, as_of, deadline):
        closes = bars_by_code[sec.code]
        bars = tuple(
            Bar(
                now - timedelta(days=len(closes) - idx),
                now - timedelta(days=len(closes) - idx) + timedelta(hours=4),
                True,
                Decimal(c),
                Decimal(c),
                Decimal(c),
                Decimal(c),
                Decimal(1000),
                Decimal(10000),
            )
            for idx, c in enumerate(closes)
        )
        return History(sec, in_spec, Stamp(f"h-{sec.code}", now, None, now.date(), "行情"), bars)

    market.history.side_effect = fake_history
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s_hit1, s_hit2, s_other, s_inc), now, snapshot_id="src-snap"
    )

    r_main = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "高档",
                ConditionGroup("all", (CompareCondition(close_op, Comparison("ge", ConstantValue(20))),)),
            ),
            RouteRule(
                "r2",
                "中档",
                ConditionGroup("all", (CompareCondition(close_op, Comparison("ge", ConstantValue(10))),)),
            ),
            RouteRule(
                "r3",
                "均线高档",
                ConditionGroup("all", (CompareCondition(ma4_op, Comparison("ge", ConstantValue(100))),)),
            ),
            RouteRule(
                "r4", "末档", ConditionGroup("all", (CompareCondition(close_op, Comparison("ge", ConstantValue(9))),))
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    r_nested = RouteNode(
        "route",
        (
            RouteRule(
                "n1",
                "高价确认",
                ConditionGroup("all", (CompareCondition(close_op, Comparison("ge", ConstantValue(25))),)),
            ),
        ),
        match_mode="exclusive",
    )
    r_empty = RouteNode(
        "route",
        (
            RouteRule(
                "e1",
                "空输入规则",
                ConditionGroup("all", (CompareCondition(close_op, Comparison("ge", ConstantValue(1))),)),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("r_main", r_main),
            _n("r_nested", r_nested),
            _n("r_empty", r_empty),
        ),
        (
            Edge("e0", "src", "out", "r_main", "in", "data"),
            Edge("e1", "r_main", "r1", "r_nested", "in", "data"),
            Edge("e2", "r_main", "r3", "r_empty", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "stats-trace-basic")
    _finished(svc, run.run_id)

    results = {r.node_id: r for r in svc.results(run.run_id).items}
    assert results["src"].input_total == 4
    assert results["r_main"].input_total == 4
    assert sum(p.total for p in results["r_main"].ports) == 4
    assert results["r_nested"].input_total == 1
    assert sum(p.total for p in results["r_nested"].ports) == 1
    assert results["r_empty"].input_total == 0
    assert all(p.total == 0 for p in results["r_empty"].ports)

    m_hit1 = svc.port_members(run.run_id, "r_main", "r1").items[0]
    assert m_hit1.matched_port_id == "r1"
    assert m_hit1.stop_reason == "matched_rule"
    assert [ev.status for ev in m_hit1.evaluations] == ["matched", "not_evaluated", "not_evaluated", "not_evaluated"]
    for later in m_hit1.evaluations[1:]:
        assert later.condition.items[0].measurement is None

    m_hit2 = svc.port_members(run.run_id, "r_main", "r2").items[0]
    assert m_hit2.matched_port_id == "r2"
    assert m_hit2.stop_reason == "matched_rule"
    assert [ev.status for ev in m_hit2.evaluations] == ["not_matched", "matched", "not_evaluated", "not_evaluated"]
    assert m_hit2.evaluations[0].condition.items[0].measurement == ComparisonMeasurement(15.0, 20.0, None)
    assert m_hit2.evaluations[1].condition.items[0].measurement == ComparisonMeasurement(15.0, 10.0, None)
    assert m_hit2.evaluations[2].condition.items[0].measurement is None
    assert m_hit2.evaluations[3].condition.items[0].measurement is None

    m_other = svc.port_members(run.run_id, "r_main", "other").items[0]
    assert m_other.matched_port_id == "other"
    assert m_other.stop_reason == "fallback_other"
    assert [ev.status for ev in m_other.evaluations] == ["not_matched", "not_matched", "not_matched", "not_matched"]

    m_inc = svc.port_members(run.run_id, "r_main", "incomputable").items[0]
    assert m_inc.matched_port_id == "incomputable"
    assert m_inc.stop_reason == "incomputable"
    assert [ev.status for ev in m_inc.evaluations] == ["not_matched", "not_matched", "not_computable", "not_evaluated"]
    assert m_inc.evaluations[3].condition.items[0].measurement is None


def test_member_trace_distinguishes_position_units_and_records_union_and_blocked_hops(workflow_setup):
    from tradedag.formula import FormulaService

    svc, db, _, _, _, ledger, execution, _ = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas

    formulas.save_formula(Definition("f_held", "持有天数", "天数:持有交易日数;", (), (Output("天数", "number"),)))
    formulas.save_formula(Definition("f_bad", "除零异常", "值:1/0;", (), (Output("值", "number"),)))
    held_op = FormulaOutputValue(FormulaUse("f_held", ("天数",), {}, None), "天数")
    bad_op = FormulaOutputValue(FormulaUse("f_bad", ("值",), {}, None), "值")

    sec = Security("SH", "600000")
    p_u1 = PositionKey("u1", sec)
    p_u2 = PositionKey("u2", sec)
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p_u1, 100, 10, 0, Decimal(10)),
        Position(p_u2, 200, 2, 0, Decimal(10)),
    )
    ledger.context.side_effect = lambda tx, p, d, last, *, need_held_days: PositionContext(
        p,
        Decimal(10),
        d,
        10 if p.unit_id == "u1" else 2,
        last,
    )

    r_days = RouteNode(
        "route",
        (
            RouteRule(
                "long",
                "持有满5天",
                ConditionGroup("all", (CompareCondition(held_op, Comparison("ge", ConstantValue(5))),)),
            ),
        ),
        match_mode="exclusive",
    )
    r_bad = RouteNode(
        "route",
        (
            RouteRule(
                "bad",
                "必然不可计算",
                ConditionGroup("all", (CompareCondition(bad_op, Comparison("gt", ConstantValue(0))),)),
            ),
        ),
        match_mode="exclusive",
        show_incomputable=True,
    )
    r_const = RouteNode(
        "route",
        (
            RouteRule(
                "c1",
                "纯常量",
                ConditionGroup("all", (CompareCondition(ConstantValue(2), Comparison("gt", ConstantValue(1))),)),
            ),
        ),
        match_mode="exclusive",
    )
    sell_rule = TradeRule(1, Pricing("value", value=FieldRefValue("market", "previous_close")))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1", "u2"))),
            _n("r_days", r_days),
            _n("r_bad", r_bad),
            _n("r_const", r_const),
            _n("u", SetNode("set", "union")),
            _n("sell", TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), sell_rule)),
        ),
        (
            Edge("e_p1", "pos", "out", "r_days", "in", "data"),
            Edge("e_p2", "pos", "out", "r_bad", "in", "data"),
            Edge("e_b_inc", "r_bad", "incomputable", "r_const", "in", "data"),
            Edge("e_d_u", "r_days", "long", "u", "in", "data"),
            Edge("e_c_u", "r_const", "c1", "u", "in", "data"),
            Edge("e_u_s", "u", "out", "sell", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph, authorized=True)
    run = svc.trigger(wid, "entry", rev, "pos-trace-run")
    _finished(svc, run.run_id)

    tr1 = svc.member_trace(run.run_id, p_u1)
    assert tr1.subject == p_u1
    assert set(tr1.node_ids) == {"pos", "r_days", "r_bad", "r_const", "u", "sell"}
    assert set(tr1.edge_ids) == {"e_p1", "e_p2", "e_b_inc", "e_d_u", "e_c_u", "e_u_s"}
    sell_hop1 = next(h for h in tr1.hops if h.node_id == "sell")
    assert sell_hop1.member_kind == "delivered"
    assert sell_hop1.trade_restricted is False
    assert [h.unit_id for h in sell_hop1.holdings] == ["u1"]

    tr2 = svc.member_trace(run.run_id, p_u2)
    assert tr2.subject == p_u2
    assert set(tr2.node_ids) == {"pos", "r_days", "r_bad", "r_const"}
    assert "e_d_u" not in tr2.edge_ids
    assert set(tr2.edge_ids) == {"e_p1", "e_p2", "e_b_inc"}
    days_hop2 = next(h for h in tr2.hops if h.node_id == "r_days")
    assert days_hop2.port_id == "other"
    assert days_hop2.stop_reason == "fallback_other"
    assert execution.plan_batch.call_count == 1
    assert [intent.position for intent in execution.plan_batch.call_args.args[0].intents] == [p_u1]


def test_route_preserves_original_rank_and_score_take_uses_current_position_and_resort_renumbers(
    workflow_setup,
) -> None:
    svc, _, sources, _, formulas, _ledger, _execution, clock = workflow_setup
    stocks = tuple(Security("SZ", f"{i:06}") for i in range(1, 6))
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", stocks, clock.now(), snapshot_id="src-135"
    )
    score_use = FormulaUse("f_score", ("分",), {}, USE.inputs)
    odd_use = FormulaUse("f_odd", ("奇",), {}, USE.inputs)
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def eval_fn(snap, inp):
        code_num = int(inp.subject.code)
        if snap.use.formula_id == "f_score":
            return {"分": float(code_num * 10)}
        return {"奇": float(code_num % 2)}

    formulas.evaluate.side_effect = eval_fn

    route_odd = RouteNode(
        "route",
        (
            RouteRule(
                "odd",
                "奇数档",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOutputValue(odd_use, "奇"), Comparison("eq", ConstantValue(1))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    route_rank2 = RouteNode(
        "route",
        (
            RouteRule(
                "top2",
                "原名次前二",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantValue(2))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    route_score30 = RouteNode(
        "route",
        (
            RouteRule(
                "high_score",
                "高评分",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "score"), Comparison("ge", ConstantValue(30))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "sort1",
                SortNode("sort", "lexicographic", (SortTerm(FormulaOutputValue(score_use, "分"), "descending", 1),)),
            ),
            _n("route_odd", route_odd),
            _n("take2", TakeNode("take", 2)),
            _n("route_rank2", route_rank2),
            _n("route_score30", route_score30),
            _n(
                "sort2",
                SortNode("sort", "lexicographic", (SortTerm(FormulaOutputValue(score_use, "分"), "descending", 1),)),
            ),
            _n("route_resorted_rank2", route_rank2),
            _n(
                "sort_lex",
                SortNode(
                    "sort",
                    "lexicographic",
                    (
                        SortTerm(FormulaOutputValue(score_use, "分"), "descending", 1),
                        SortTerm(FormulaOutputValue(odd_use, "奇"), "descending", 1),
                    ),
                ),
            ),
            _n("route_lex_odd", route_odd),
            _n("take_lex2", TakeNode("take", 2)),
        ),
        (
            Edge("e0", "src", "out", "sort1", "in", "data"),
            Edge("e1", "sort1", "out", "route_odd", "in", "data"),
            Edge("e2", "route_odd", "odd", "take2", "in", "data"),
            Edge("e3", "route_odd", "odd", "route_rank2", "in", "data"),
            Edge("e4", "route_odd", "odd", "route_score30", "in", "data"),
            Edge("e5", "route_odd", "odd", "sort2", "in", "data"),
            Edge("e6", "sort2", "out", "route_resorted_rank2", "in", "data"),
            Edge("e7", "src", "out", "sort_lex", "in", "data"),
            Edge("e8", "sort_lex", "out", "route_lex_odd", "in", "data"),
            Edge("e9", "route_lex_odd", "odd", "take_lex2", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "rank-score-take-135")
    assert _finished(svc, run.run_id).status == "succeeded"
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    odd_members = svc.port_members(run.run_id, "route_odd", "odd").items
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in odd_members] == [
        ("000005", 1, 50.0, "sort1"),
        ("000003", 3, 30.0, "sort1"),
        ("000001", 5, 10.0, "sort1"),
    ]

    taken = svc.members(states["take2"].result_id).items
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in taken] == [
        ("000005", 1, 50.0, "sort1"),
        ("000003", 3, 30.0, "sort1"),
    ]

    rank_hit = svc.port_members(run.run_id, "route_rank2", "top2").items
    rank_other = svc.port_members(run.run_id, "route_rank2", "other").items
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in rank_hit] == [("000005", 1, 50.0, "sort1")]
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in rank_other] == [
        ("000003", 3, 30.0, "sort1"),
        ("000001", 5, 10.0, "sort1"),
    ]

    score_hit = svc.port_members(run.run_id, "route_score30", "high_score").items
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in score_hit] == [
        ("000005", 1, 50.0, "sort1"),
        ("000003", 3, 30.0, "sort1"),
    ]

    resorted = svc.members(states["sort2"].result_id).items
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in resorted] == [
        ("000005", 1, 50.0, "sort2"),
        ("000003", 2, 30.0, "sort2"),
        ("000001", 3, 10.0, "sort2"),
    ]
    resorted_hit = svc.port_members(run.run_id, "route_resorted_rank2", "top2").items
    assert [(m.subject.code, m.rank, m.sort_node_id) for m in resorted_hit] == [
        ("000005", 1, "sort2"),
        ("000003", 2, "sort2"),
    ]

    lex_taken = svc.members(states["take_lex2"].result_id).items
    assert [(m.subject.code, m.rank, m.score, m.sort_node_id) for m in lex_taken] == [
        ("000005", 1, None, "sort_lex"),
        ("000003", 3, None, "sort_lex"),
    ]


def test_set_operation_clears_rank_and_never_inherits_priority_from_wiring_rule_order_or_completion_time(
    workflow_setup,
) -> None:
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    s_high = Security("SZ", "000005")
    s_low = Security("SZ", "000001")
    score_use = FormulaUse("f_score", ("分",), {}, USE.inputs)
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snap, inp: {"分": float(int(inp.subject.code) * 10)}
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(100000), Decimal(0), 0, ()) for i in ids
    )
    buy_rule = TradeRule(0, Pricing("counterparty", rank=1))

    high_rule = RouteRule(
        "r_high",
        "高分档",
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(score_use, "分"), Comparison("ge", ConstantValue(50))),)
        ),
    )
    low_rule = RouteRule(
        "r_low",
        "低分档",
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(score_use, "分"), Comparison("le", ConstantValue(10))),)
        ),
    )

    def run_variant(rules: tuple[RouteRule, ...], edges_into_set: tuple[Edge, ...], *, resort: bool) -> list[str]:
        execution.plan_batch.reset_mock()
        sources.candidates.side_effect = None
        sources.candidates.return_value = SourceResult(
            "niulai", "s", clock.now().date(), "complete", (s_high, s_low), clock.now(), snapshot_id="src-prio"
        )
        nodes = [
            _n("src", SourceNode("source", "niulai", "s")),
            _n(
                "sort1",
                SortNode("sort", "lexicographic", (SortTerm(FormulaOutputValue(score_use, "分"), "descending", 1),)),
            ),
            _n("route", RouteNode("route", rules, match_mode="exclusive")),
            _n("union", SetNode("set", "union")),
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
        ]
        edges = [
            Edge("e0", "src", "out", "sort1", "in", "data"),
            Edge("e1", "sort1", "out", "route", "in", "data"),
            *edges_into_set,
        ]
        if resort:
            nodes.append(
                _n(
                    "sort2",
                    SortNode(
                        "sort", "lexicographic", (SortTerm(FormulaOutputValue(score_use, "分"), "descending", 1),)
                    ),
                )
            )
            edges.extend(
                [
                    Edge("e_u_s2", "union", "out", "sort2", "in", "data"),
                    Edge("e_s2_b", "sort2", "out", "buy", "in", "data"),
                ]
            )
        else:
            edges.append(Edge("e_u_b", "union", "out", "buy", "in", "data"))
        wid, rev = _ready(svc, Graph(tuple(nodes), tuple(edges)), authorized=True)
        run = svc.trigger(wid, "entry", rev, f"prio-{len(rules)}-{resort}")
        assert _finished(svc, run.run_id).status == "succeeded"
        states = {s.node_id: s for s in svc.results(run.run_id).items}
        union_members = svc.members(states["union"].result_id).items
        assert all(m.rank is None and m.score is None and m.sort_node_id is None for m in union_members)
        assert [m.subject.code for m in union_members] == ["000001", "000005"]
        trace = svc.member_trace(run.run_id, s_high)
        assert [(hop.rank, hop.score) for hop in trace.hops if hop.node_id in ("sort1", "route", "union")] == [
            (1, 50),
            (1, 50),
            (None, None),
        ]
        execution.plan_batch.assert_called_once()
        intents = execution.plan_batch.call_args.args[0].intents
        return [it.position.security.code for it in sorted(intents, key=lambda it: it.sequence)]

    e_high = Edge("e_h", "route", "r_high", "union", "in", "data")
    e_low = Edge("e_l", "route", "r_low", "union", "in", "data")

    assert run_variant((high_rule, low_rule), (e_high, e_low), resort=False) == ["000001", "000005"]
    assert run_variant((high_rule, low_rule), (e_low, e_high), resort=False) == ["000001", "000005"]
    assert run_variant((low_rule, high_rule), (e_low, e_high), resort=False) == ["000001", "000005"]

    execution.plan_batch.reset_mock()
    calls = {"high": 0}
    completed: list[str] = []

    def delayed_sources(plugin_id, strategy_id, trading_date, deadline):
        now = clock.now()
        if strategy_id == "a":
            calls["high"] += 1
            if calls["high"] == 1:
                return SourceResult(plugin_id, strategy_id, trading_date, "pending", (), now, next_check_at=now)
            completed.append("high")
            return SourceResult(
                plugin_id, strategy_id, trading_date, "complete", (s_high,), now, snapshot_id="snap-high"
            )
        completed.append("low")
        return SourceResult(plugin_id, strategy_id, trading_date, "complete", (s_low,), now, snapshot_id="snap-low")

    sources.candidates.side_effect = delayed_sources
    g_async = Graph(
        (
            _n("src_h", SourceNode("source", "niulai", "a")),
            _n("src_l", SourceNode("source", "niulai", "b")),
            _n("union", SetNode("set", "union")),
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
            Edge("e0", "src_h", "out", "union", "in", "data"),
            Edge("e1", "src_l", "out", "union", "in", "data"),
            Edge("e2", "union", "out", "buy", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, g_async, authorized=True)
    run = svc.trigger(wid, "entry", rev, "async-completion-order")
    assert _finished(svc, run.run_id).status == "succeeded"
    assert completed == ["low", "high"]
    execution.plan_batch.assert_called_once()
    async_intents = execution.plan_batch.call_args.args[0].intents
    assert [it.position.security.code for it in sorted(async_intents, key=lambda it: it.sequence)] == [
        "000001",
        "000005",
    ]

    assert run_variant((high_rule, low_rule), (e_high, e_low), resort=True) == ["000005", "000001"]


def test_sort_all_members_incomputable_blocks_downstream_route_take_and_buy(workflow_setup) -> None:
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    stocks = tuple(Security("SZ", f"{i:06}") for i in range(1, 4))
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "complete", stocks, clock.now(), snapshot_id="src-all-bad"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snap, inp: (_ for _ in ()).throw(
        Rejected(Problem("history_short", "历史 K 线不足", subject=inp.subject))
    )
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5), False, Decimal(100000), Decimal(0), 0, ()) for i in ids
    )
    rank_route = RouteNode(
        "route",
        (
            RouteRule(
                "top2",
                "前二",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantValue(2))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("sort", SortNode("sort", "weighted", (SortTerm(FormulaOutputValue(USE, "out"), "descending", 1),))),
            _n("route", rank_route),
            _n("take", TakeNode("take", 2)),
            _n(
                "buy",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(0, Pricing("counterparty", rank=1)),
                ),
            ),
        ),
        (
            Edge("e0", "src", "out", "sort", "in", "data"),
            Edge("e1", "sort", "out", "route", "in", "data"),
            Edge("e2", "route", "top2", "take", "in", "data"),
            Edge("e3", "take", "out", "buy", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph, authorized=True)
    run = svc.trigger(wid, "entry", rev, "sort-all-unknown")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    assert states["sort"].status == "not_computable"
    assert states["sort"].total == 0 and states["sort"].skipped_total == 3
    assert states["sort"].problem is not None and states["sort"].problem.code == "history_short"
    assert states["route"].status == "blocked"
    assert states["take"].status == "blocked"
    assert states["buy"].status == "blocked"
    execution.plan_batch.assert_not_called()


def test_intra_round_reuses_inputs_and_factors_across_rules_nodes_and_sort_with_unit_and_short_circuit_isolation(
    workflow_setup,
):
    svc, _, _, market, formulas, ledger, _, clock = workflow_setup
    now = clock.now()
    sec_a = Security("SH", "600000")
    p_u1 = PositionKey("u1", sec_a)
    p_u2 = PositionKey("u2", sec_a)

    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 10), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p_u1, 100, 100, 0, Decimal("10.0")),
        Position(p_u2, 100, 100, 0, Decimal("12.0")),
    )

    context_calls: list[tuple[PositionKey, Decimal | None, bool]] = []

    def fake_context(tx, p, d, last, *, need_held_days):
        context_calls.append((p, last, need_held_days))
        cost = Decimal("10.0") if p == p_u1 else Decimal("12.0")
        return PositionContext(p, cost, d, 10 if p == p_u1 else 2, last)

    ledger.context.side_effect = fake_context

    history_calls: list[tuple[Security, InputSpec]] = []

    def fake_history(sec, spec, as_of, deadline):
        history_calls.append((sec, spec))
        return History(
            sec,
            spec,
            Stamp(f"h-{len(history_calls)}-{sec.code}", now, None, now.date(), "测试历史"),
            (
                Bar(
                    now, now, True, Decimal(10), Decimal(11), Decimal(9), Decimal("10.5"), Decimal(1000), Decimal(10500)
                ),
            ),
        )

    market.history.side_effect = fake_history

    quote_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []

    def fake_quote_many(secs, deadline, *, fields):
        quote_calls.append((tuple(secs), tuple(fields)))
        call_no = len(quote_calls)
        return {
            sec: Quote(
                sec,
                Stamp(f"q-{call_no}-{sec.code}", now, None, now.date(), "测试报价"),
                Decimal("12.5"),
                Decimal("12.0"),
                None,
                None,
                (),
                (),
                None,
                high=Decimal("12.8"),
                low=Decimal("11.9"),
                volume_shares=Decimal(1000),
                amount=Decimal(12500),
                problems=(),
            )
            for sec in secs
        }

    market.quote_many.side_effect = fake_quote_many

    facts_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []

    def fake_facts_many(secs, deadline, *, fields):
        facts_calls.append((tuple(secs), tuple(fields)))
        call_no = len(facts_calls)
        return {
            sec: SecurityFacts(
                replace(sec, name="测试股"),
                Stamp(f"f-{call_no}-{sec.code}", now, None, now.date(), "测试事实"),
                ordinary_a_share=True,
                st=False,
                suspended=False,
            )
            for sec in secs
        }

    market.facts_many.side_effect = fake_facts_many

    snap_counter = 0

    def unique_snap(tx, r, u):
        nonlocal snap_counter
        snap_counter += 1
        return FormulaSnapshot(
            f"{r}-{snap_counter}", r, Definition(u.formula_id, "值", "out:1;", (), (Output("out", "number"),)), u
        )

    formulas.snapshot.side_effect = unique_snap

    def fake_deps(definition, use):
        if use.formula_id == "f_combo":
            return Dependencies(("close",), ("last",), (), 1, ("is_st",))
        if use.formula_id == "f_pos":
            return Dependencies((), ("last",), ("return_pct", "held_days"), 0, ())
        return Dependencies((), (), (), 0, ())

    formulas.dependencies.side_effect = fake_deps

    eval_calls: list[tuple[str, tuple[str, ...], Subject, float | None]] = []

    def fake_evaluate(snap, inputs):
        n_spec = snap.use.parameters.get("N")
        n_param = float(n_spec.value) if isinstance(n_spec, ConstantValue) else None
        eval_calls.append((snap.use.formula_id, snap.use.outputs, inputs.subject, n_param))
        if snap.use.formula_id == "f_combo":
            base = 20.0 if n_param == 5.0 else 50.0
            all_vals = {"ma": base, "sig": 1.0}
            return {k: all_vals[k] for k in snap.use.outputs}
        if snap.use.formula_id == "f_pos":
            assert inputs.position is not None and inputs.current is not None and inputs.current.last is not None
            ret = float((inputs.current.last - inputs.position.cost_price) / inputs.position.cost_price * 100)
            return {"ret": ret}
        raise AssertionError(f"unexpected formula {snap.use.formula_id}")

    formulas.evaluate.side_effect = fake_evaluate

    kline10 = KlineInput("day", "none", False, None)
    combo_multi = FormulaUse("f_combo", ("ma", "sig"), {"N": ConstantValue(5.0)}, kline10)
    combo_single = FormulaUse("f_combo", ("ma",), {"N": ConstantValue(5.0)}, kline10)
    pos_use = FormulaUse("f_pos", ("ret",), {}, None)

    r1 = RouteNode(
        "route",
        (
            RouteRule(
                "r1_high",
                "高阈值",
                ConditionGroup(
                    "all",
                    (
                        ConditionGroup(
                            "all",
                            (
                                CompareCondition(
                                    FormulaOutputValue(replace(combo_multi, outputs=("ma",)), "ma"),
                                    Comparison("ge", ConstantValue(100.0)),
                                ),
                                CompareCondition(
                                    FormulaOutputValue(replace(combo_multi, outputs=("sig",)), "sig"),
                                    Comparison("eq", ConstantValue(1.0)),
                                ),
                            ),
                        ),
                    ),
                ),
            ),
            RouteRule(
                "r1_mid",
                "中档收益",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(FormulaOutputValue(combo_single, "ma"), Comparison("ge", ConstantValue(10.0))),
                        CompareCondition(FormulaOutputValue(pos_use, "ret"), Comparison("ge", ConstantValue(15.0))),
                    ),
                ),
            ),
            RouteRule(
                "r1_short",
                "短路验证",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(ConstantValue(1.0), Comparison("gt", ConstantValue(2.0))),
                        CompareCondition(FormulaOutputValue(combo_single, "ma"), Comparison("ge", ConstantValue(0.0))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    r2 = RouteNode(
        "route",
        (
            RouteRule(
                "r2_ok",
                "二阶段复核",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(FormulaOutputValue(combo_single, "ma"), Comparison("ge", ConstantValue(15.0))),
                        CompareCondition(FormulaOutputValue(pos_use, "ret"), Comparison("ge", ConstantValue(20.0))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    sort_node = SortNode(
        "sort", "lexicographic", (SortTerm(FormulaOutputValue(combo_single, "ma"), "descending", 1.0),)
    )

    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1", "u2"))),
            _n("r1", r1),
            _n("r2", r2),
            _n("sort", sort_node),
        ),
        (
            Edge("e1", "pos", "out", "r1", "in", "data"),
            Edge("e2", "r1", "r1_mid", "r2", "in", "data"),
            Edge("e3", "r2", "r2_ok", "sort", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)

    run1 = svc.trigger(wid, "entry", rev, "reuse-run-1")
    assert _finished(svc, run1.run_id).status == "succeeded"

    assert len(history_calls) == 1
    assert len(quote_calls) == 1
    assert len(facts_calls) == 1
    assert [p for p, _, _ in context_calls] == [p_u1, p_u2]
    assert eval_calls == [
        ("f_combo", ("ma",), p_u1, 5.0),
        ("f_pos", ("ret",), p_u1, None),
        ("f_pos", ("ret",), p_u2, None),
    ]

    assert [
        (m.subject, [h.unit_id for h in m.holdings]) for m in svc.port_members(run1.run_id, "r1", "r1_mid").items
    ] == [(SEC, ["u1"])]
    assert [
        (m.subject, [h.unit_id for h in m.holdings]) for m in svc.port_members(run1.run_id, "r2", "r2_ok").items
    ] == [(SEC, ["u1"])]
    assert [
        (m.subject, [h.unit_id for h in m.holdings]) for m in svc.port_members(run1.run_id, "sort", "out").items
    ] == [(SEC, ["u1"])]
    other_members = svc.port_members(run1.run_id, "r1", "other").items
    assert [(m.subject, [h.unit_id for h in m.holdings]) for m in other_members] == [(SEC, ["u2"])]
    short_rule_eval = other_members[0].evaluations[2]
    assert short_rule_eval.port_id == "r1_short"
    assert short_rule_eval.status == "not_matched"
    assert short_rule_eval.condition.items[0].status == "not_matched"
    assert short_rule_eval.condition.items[1].status == "not_evaluated"
    assert short_rule_eval.condition.items[1].measurement is None

    results_by_node = {r.node_id: r for r in svc.results(run1.run_id).items}
    r1_stamps = {s.input_id for s in results_by_node["r1"].inputs}
    r2_stamps = {s.input_id for s in results_by_node["r2"].inputs}
    sort_stamps = {s.input_id for s in results_by_node["sort"].inputs}
    assert "h-1-600000" in r1_stamps and "h-1-600000" in r2_stamps and "h-1-600000" in sort_stamps
    assert "q-1-600000" in r1_stamps and "q-1-600000" in r2_stamps and "q-1-600000" in sort_stamps
    assert "f-1-600000" in r1_stamps and "f-1-600000" in r2_stamps and "f-1-600000" in sort_stamps

    run2 = svc.trigger(wid, "entry", rev, "reuse-run-2")
    assert _finished(svc, run2.run_id).status == "succeeded"
    assert len(history_calls) == 2
    assert len(quote_calls) == 2
    assert len(facts_calls) == 2
    assert len(context_calls) == 4
    assert len(eval_calls) == 6


def test_intra_round_cache_isolates_params_input_specs_and_evidence_with_identical_results(workflow_setup):
    svc, _, sources, market, formulas, _, _, clock = workflow_setup
    now = clock.now()
    s1 = Security("SH", "600000")
    s2 = Security("SZ", "000001")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", now.date(), "complete", (s1, s2), now, snapshot_id="src-snap"
    )

    history_calls: list[tuple[Security, InputSpec]] = []

    def fake_history(sec, spec, as_of, deadline):
        history_calls.append((sec, spec))
        return History(
            sec,
            spec,
            Stamp(f"h-{spec.window}-{sec.code}-{len(history_calls)}", now, None, now.date(), "测试历史"),
            (Bar(now, now, True, Decimal(10), Decimal(11), Decimal(9), Decimal(10), Decimal(100), Decimal(1000)),),
        )

    market.history.side_effect = fake_history
    snap_counter = 0

    def unique_snap(tx, r, u):
        nonlocal snap_counter
        snap_counter += 1
        return FormulaSnapshot(
            f"{r}-{snap_counter}", r, Definition(u.formula_id, "值", "out:1;", (), (Output("out", "number"),)), u
        )

    formulas.snapshot.side_effect = unique_snap
    formulas.dependencies.side_effect = lambda d, u: Dependencies(
        ("close",), (), (), u.inputs.window if u.inputs and u.inputs.window else 1, ()
    )

    eval_calls: list[tuple[float, int, Subject]] = []

    def fake_evaluate(snap, inputs):
        n_spec = snap.use.parameters["N"]
        assert isinstance(n_spec, ConstantValue)
        n_param = float(n_spec.value)
        assert snap.use.inputs is not None and snap.use.inputs.window is not None
        window = snap.use.inputs.window
        eval_calls.append((n_param, window, inputs.subject))
        offset = 0.0 if inputs.subject == s1 else -10.0
        return {"ma": n_param + window + offset}

    formulas.evaluate.side_effect = fake_evaluate

    spec10 = InputSpec("day", "none", False, 10)
    spec20 = InputSpec("day", "none", False, 20)
    kline10 = KlineInput("day", "none", False, 10)
    kline20 = KlineInput("day", "none", False, 20)
    use_n5_w10 = FormulaUse("ma", ("ma",), {"N": ConstantValue(5.0)}, kline10)
    use_n20_w10 = FormulaUse("ma", ("ma",), {"N": ConstantValue(20.0)}, kline10)
    use_n5_w20 = FormulaUse("ma", ("ma",), {"N": ConstantValue(5.0)}, kline20)

    r1 = RouteNode(
        "route",
        (
            RouteRule(
                "r_hit",
                "组合阈值",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(FormulaOutputValue(use_n5_w10, "ma"), Comparison("ge", ConstantValue(10.0))),
                        CompareCondition(FormulaOutputValue(use_n20_w10, "ma"), Comparison("ge", ConstantValue(25.0))),
                        CompareCondition(FormulaOutputValue(use_n5_w20, "ma"), Comparison("ge", ConstantValue(20.0))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("r1", r1)),
        (Edge("e1", "src", "out", "r1", "in", "data"),),
    )
    wid, rev = _ready(svc, graph)
    run = svc.trigger(wid, "entry", rev, "isolation-params-specs")
    assert _finished(svc, run.run_id).status == "succeeded"

    assert [m.subject for m in svc.port_members(run.run_id, "r1", "r_hit").items] == [s1]
    assert [m.subject for m in svc.port_members(run.run_id, "r1", "other").items] == [s2]
    assert history_calls == [(s1, spec10), (s2, spec10), (s1, spec20)]
    assert eval_calls == [
        (5.0, 10, s1),
        (5.0, 10, s2),
        (20.0, 10, s1),
        (5.0, 20, s1),
    ]

    snap = FormulaSnapshot(
        "snap-1", "run-x", Definition("ma", "均线", "ma:1;", (), (Output("ma", "number"),)), use_n5_w10
    )
    rows = (Member(s1, (), (), None, None, None, None),)
    cfg = _route_config(CompareCondition(FormulaOutputValue(use_n5_w10, "ma"), Comparison("ge", ConstantValue(15.0))))
    calls_direct = 0

    def direct_eval(sn, inp):
        nonlocal calls_direct
        calls_direct += 1
        assert inp.history is not None
        return {"ma": 20.0 if inp.history.stamp.input_id == "h-v1" else 5.0}

    svc_mock = Mock()
    svc_mock.clock = clock
    svc_mock.formulas.dependencies.return_value = Dependencies(("close",), (), (), 1, ())
    svc_mock.formulas.evaluate.side_effect = direct_eval
    svc_mock.market.cached_name.return_value = None
    direct_histories = iter(
        (
            History(s1, spec10, Stamp("h-v1", now, None, now.date(), "v1"), ()),
            History(s1, spec10, Stamp("h-v2", now, None, now.date(), "v2"), ()),
        )
    )
    svc_mock.market.history_many.side_effect = lambda secs, spec, as_of, deadline, *, refresh=False: {
        sec: next(direct_histories) for sec in secs
    }
    out1 = calculate_route(
        svc_mock,
        "r1",
        cfg,
        rows,
        {dump(use_n5_w10): snap},
        RoundCache(),
        Evidence(now + timedelta(seconds=60)),
        60,
        lambda: None,
    )
    out2 = calculate_route(
        svc_mock,
        "r2",
        cfg,
        rows,
        {dump(use_n5_w10): snap},
        RoundCache(),
        Evidence(now + timedelta(seconds=60)),
        60,
        lambda: None,
    )
    assert calls_direct == 2
    assert [m.subject for m in out1.by_port["rule-1"]] == [s1]
    assert [m.subject for m in out2.by_port["other"]] == [s1]

    rc_slice = RoundCache()
    slice_calls: list[InputSpec] = []

    def load_bars(spec: InputSpec) -> History:
        slice_calls.append(spec)
        bars = tuple(
            Bar(
                now - timedelta(days=spec.window - idx),
                now - timedelta(days=spec.window - idx) + timedelta(hours=4),
                True,
                Decimal(10),
                Decimal(11),
                Decimal(9),
                Decimal(10 + idx),
                Decimal(100),
                Decimal(1000),
            )
            for idx in range(spec.window)
        )
        return History(s1, spec, Stamp(f"h-{spec.window}", now, None, now.date(), "v"), bars)

    wide = rc_slice.get_history(s1, spec20, lambda: load_bars(spec20))
    narrow = rc_slice.get_history(s1, spec10, lambda: load_bars(spec10))
    assert slice_calls == [spec20]
    assert len(wide.bars) == 20 and len(narrow.bars) == 10
    assert narrow.bars == wide.bars[-10:]
    assert narrow.stamp == wide.stamp

    from tradedag.formula.validation import compile_expression

    sel1 = compile_expression("C > O", KlineInput("day", "none", False, None), external_variables={"持仓成本价"})
    sel2 = compile_expression("C > O", KlineInput("day", "none", False, None), external_variables={"持仓成本价"})
    assert sel1 is sel2

    def run_pipeline(shared: bool):
        m_svc = Mock()
        m_svc.clock = clock
        m_svc.formulas.dependencies.return_value = Dependencies(("close",), (), (), 1, ())
        m_svc.formulas.evaluate.side_effect = lambda sn, inp: {"ma": 22.0 if inp.subject == s1 else 8.0}
        m_svc.market.cached_name.return_value = None
        m_svc.market.history.side_effect = lambda sec, sp, as_of, dl: History(
            sec, sp, Stamp(f"same-h-{sec.code}", now, None, now.date(), "v"), ()
        )
        m_svc.market.history_many.side_effect = lambda secs, sp, as_of, dl, *, refresh=False: {
            sec: m_svc.market.history(sec, sp, as_of, dl) for sec in secs
        }
        init_rows = tuple(Member(sec, (), (), None, None, None, None) for sec in (s1, s2))
        snaps = {dump(use_n5_w10): snap}
        rc = RoundCache() if shared else None
        ev1 = Evidence(now + timedelta(seconds=60))
        res_r1 = calculate_route(
            m_svc, "r1", cfg, init_rows, snaps, rc if rc is not None else RoundCache(), ev1, 60, lambda: None
        )
        ev2 = Evidence(now + timedelta(seconds=60))
        sort_cfg = SortNode(
            "sort", "lexicographic", (SortTerm(FormulaOutputValue(use_n5_w10, "ma"), "descending", 1.0),)
        )
        res_sort = calculate_sort(
            m_svc,
            "sort",
            sort_cfg,
            res_r1.by_port["rule-1"],
            snaps,
            rc if rc is not None else RoundCache(),
            ev2,
            60,
            lambda: None,
        ).members
        return res_r1, res_sort, m_svc.market.history.call_count, m_svc.formulas.evaluate.call_count

    with patch.object(nodes_common, "_params_key", wraps=nodes_common._params_key) as normalize:
        r1_cached, sort_cached, h_cached, e_cached = run_pipeline(shared=True)
        assert normalize.call_count == 1
        normalize.reset_mock()
        r1_fresh, sort_fresh, h_fresh, e_fresh = run_pipeline(shared=False)
        assert normalize.call_count == 2
    assert r1_cached == r1_fresh
    assert sort_cached == sort_fresh
    assert (h_cached, e_cached) == (2, 2)
    assert (h_fresh, e_fresh) == (3, 3)


def test_round_cache_wider_problem_does_not_poison_narrower_quote_or_facts_lookup() -> None:
    clock = Clock()
    now = clock.now()
    s1 = Security("SH", "600001")
    use_q_wide = FormulaUse("q_wide", ("v",), {}, None)
    use_q_narrow = FormulaUse("q_narrow", ("v",), {}, None)
    use_q_super = FormulaUse("q_super", ("v",), {}, None)
    snaps_q = {
        dump(u): FormulaSnapshot(
            f"snap-{u.formula_id}",
            "run-q",
            Definition(u.formula_id, u.formula_id, "v:1;", (), (Output("v", "number"),)),
            u,
        )
        for u in (use_q_wide, use_q_narrow, use_q_super)
    }
    deps_q = {
        "q_wide": Dependencies((), ("amount", "last"), (), 0, ()),
        "q_narrow": Dependencies((), ("last",), (), 0, ()),
        "q_super": Dependencies((), ("amount", "last", "volume_shares"), (), 0, ()),
    }

    def run_quote_pipeline(shared: bool):
        quote_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
        m_svc = Mock()
        m_svc.clock = clock
        m_svc.market.cached_name.return_value = None
        m_svc.formulas.dependencies.side_effect = lambda dfn, use: deps_q[dfn.formula_id]
        m_svc.formulas.evaluate.side_effect = lambda sn, inp: {"v": float(inp.current.last)}

        def quote_many(secs, dl, *, fields):
            quote_calls.append((tuple(secs), tuple(fields)))
            out = {}
            for sec in secs:
                if "amount" in fields:
                    out[sec] = Problem("missing_input", "缺少成交额", subject=sec, field="amount")
                else:
                    out[sec] = Quote(
                        sec,
                        Stamp("q-last", now, None, now.date(), "q"),
                        Decimal("12.5"),
                        None,
                        None,
                        None,
                        (),
                        (),
                        None,
                        high=None,
                        low=None,
                        volume_shares=None,
                        amount=None,
                        problems=(),
                    )
            return out

        m_svc.market.quote_many.side_effect = quote_many
        init_rows = (Member(s1, (), (), None, None, None, None),)
        rc = RoundCache() if shared else None
        r1 = calculate_route(
            m_svc,
            "r1",
            _route_config(CompareCondition(FormulaOutputValue(use_q_wide, "v"), Comparison("ge", ConstantValue(10.0)))),
            init_rows,
            snaps_q,
            rc if rc is not None else RoundCache(),
            Evidence(now + timedelta(seconds=60)),
            60,
            lambda: None,
        )
        r2_input = tuple(
            replace(m, problem=None, evaluations=(), matched_port_id=None, stop_reason=None, trade_restricted=True)
            for m in r1.incomputable
        )
        r2 = calculate_route(
            m_svc,
            "r2",
            _route_config(
                CompareCondition(FormulaOutputValue(use_q_narrow, "v"), Comparison("ge", ConstantValue(10.0)))
            ),
            r2_input,
            snaps_q,
            rc if rc is not None else RoundCache(),
            Evidence(now + timedelta(seconds=60)),
            60,
            lambda: None,
        )
        r3 = calculate_route(
            m_svc,
            "r3",
            _route_config(
                CompareCondition(FormulaOutputValue(use_q_super, "v"), Comparison("ge", ConstantValue(10.0)))
            ),
            init_rows,
            snaps_q,
            rc if rc is not None else RoundCache(),
            Evidence(now + timedelta(seconds=60)),
            60,
            lambda: None,
        )
        return r1, r2, r3, quote_calls

    q_r1_c, q_r2_c, q_r3_c, q_calls_c = run_quote_pipeline(shared=True)
    q_r1_f, q_r2_f, q_r3_f, q_calls_f = run_quote_pipeline(shared=False)
    assert [m.subject for m in q_r1_c.incomputable] == [s1]
    assert [m.subject for m in q_r2_c.by_port["rule-1"]] == [s1]
    assert [m.subject for m in q_r3_c.incomputable] == [s1]
    assert (q_r1_c, q_r2_c, q_r3_c) == (q_r1_f, q_r2_f, q_r3_f)
    assert len(q_calls_c) == 2
    assert len(q_calls_f) == 3

    use_f_wide = FormulaUse("f_wide", ("v",), {}, None)
    use_f_narrow = FormulaUse("f_narrow", ("v",), {}, None)
    use_f_super = FormulaUse("f_super", ("v",), {}, None)
    snaps_f = {
        dump(u): FormulaSnapshot(
            f"snap-{u.formula_id}",
            "run-f",
            Definition(u.formula_id, u.formula_id, "v:1;", (), (Output("v", "number"),)),
            u,
        )
        for u in (use_f_wide, use_f_narrow, use_f_super)
    }
    deps_f = {
        "f_wide": Dependencies((), (), (), 0, ("circulating_shares", "total_shares")),
        "f_narrow": Dependencies((), (), (), 0, ("circulating_shares",)),
        "f_super": Dependencies((), (), (), 0, ("circulating_shares", "name", "total_shares")),
    }

    def run_facts_pipeline(shared: bool):
        facts_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
        known_names: dict[Security, str] = {}
        m_svc = Mock()
        m_svc.clock = clock
        m_svc.market.cached_name.side_effect = known_names.get
        m_svc.formulas.dependencies.side_effect = lambda dfn, use: deps_f[dfn.formula_id]
        m_svc.formulas.evaluate.side_effect = lambda sn, inp: {"v": float(inp.facts.circulating_shares)}

        def facts_many(secs, dl, *, fields):
            facts_calls.append((tuple(secs), tuple(fields)))
            out = {}
            for sec in secs:
                if "total_shares" in fields:
                    out[sec] = Problem("missing_input", "缺少总股本", subject=sec, field="total_shares")
                else:
                    known_names[sec] = "测试股"
                    out[sec] = SecurityFacts(
                        replace(sec, name="测试股"),
                        Stamp("f-float", now, None, now.date(), "f"),
                        ordinary_a_share=True,
                        st=False,
                        suspended=False,
                        circulating_shares=Decimal(1000),
                    )
            return out

        m_svc.market.facts_many.side_effect = facts_many
        init_rows = (Member(s1, (), (), None, None, None, None),)
        rc = RoundCache() if shared else None
        r1 = calculate_route(
            m_svc,
            "r1",
            _route_config(
                CompareCondition(FormulaOutputValue(use_f_wide, "v"), Comparison("ge", ConstantValue(500.0)))
            ),
            init_rows,
            snaps_f,
            rc if rc is not None else RoundCache(),
            Evidence(now + timedelta(seconds=60)),
            60,
            lambda: None,
        )
        r2_input = tuple(
            replace(m, problem=None, evaluations=(), matched_port_id=None, stop_reason=None, trade_restricted=True)
            for m in r1.incomputable
        )
        r2 = calculate_route(
            m_svc,
            "r2",
            _route_config(
                CompareCondition(FormulaOutputValue(use_f_narrow, "v"), Comparison("ge", ConstantValue(500.0)))
            ),
            r2_input,
            snaps_f,
            rc if rc is not None else RoundCache(),
            Evidence(now + timedelta(seconds=60)),
            60,
            lambda: None,
        )
        r3 = calculate_route(
            m_svc,
            "r3",
            _route_config(
                CompareCondition(FormulaOutputValue(use_f_super, "v"), Comparison("ge", ConstantValue(500.0)))
            ),
            init_rows,
            snaps_f,
            rc if rc is not None else RoundCache(),
            Evidence(now + timedelta(seconds=60)),
            60,
            lambda: None,
        )
        return r1, r2, r3, facts_calls

    f_r1_c, f_r2_c, f_r3_c, f_calls_c = run_facts_pipeline(shared=True)
    f_r1_f, f_r2_f, f_r3_f, f_calls_f = run_facts_pipeline(shared=False)
    assert [m.subject for m in f_r1_c.incomputable] == [s1]
    assert [m.subject for m in f_r2_c.by_port["rule-1"]] == [s1]
    assert [m.subject for m in f_r3_c.incomputable] == [s1]
    assert (f_r1_c, f_r2_c, f_r3_c) == (f_r1_f, f_r2_f, f_r3_f)
    assert len(f_calls_c) == 2
    assert len(f_calls_f) == 3


def test_per_unit_flat_filtering_fixed_unit_ref_pure_market_and_read_failure(workflow_setup):
    from types import SimpleNamespace

    from tradedag.trading.models import Position
    from tradedag.workflow.models import SecuritiesNode

    svc, _, _, market, _, ledger, execution, clock = workflow_setup
    sec_a = Security("SZ", "000001", "股票A")
    sec_b = Security("SZ", "000002", "股票B")
    sec_c = Security("SZ", "000003", "股票C")
    now = clock.now()

    pos_a = Position(PositionKey("uA", sec_a), 500, 500, 0, Decimal(10))
    pos_b = Position(PositionKey("uB", sec_b), 300, 300, 0, Decimal(20))

    def ledger_positions(tx, uids):
        out = []
        if "uA" in uids:
            out.append(pos_a)
        if "uB" in uids:
            out.append(pos_b)
        return tuple(out)

    ledger.positions.side_effect = ledger_positions
    ledger.units.side_effect = lambda tx, uids: tuple(
        SimpleNamespace(unit_id=u, archived=False, environment="live") for u in uids
    )
    market.quote_many.side_effect = lambda secs, dl, *, fields=(): {
        sec: Quote(
            sec,
            Stamp(f"q-{sec.code}", now, None, now.date(), "m"),
            Decimal(12),
            Decimal(11),
            Decimal(10),
            Decimal("0.20"),
            (),
            (),
            None,
            high=Decimal(12),
            volume_shares=Decimal(1000),
            amount=Decimal(12000),
            low=Decimal(10),
            problems=(),
        )
        for sec in secs
    }

    flat_rule = RouteRule(
        "flat",
        "空仓",
        ConditionGroup(
            "all", (CompareCondition(FieldRefValue("position", "shares"), Comparison("eq", ConstantValue(0))),)
        ),
    )
    market_rule = RouteRule(
        "mkt",
        "现价大于5",
        ConditionGroup("all", (CompareCondition(FieldRefValue("market", "last"), Comparison("gt", ConstantValue(5))),)),
    )
    g = Graph(
        (
            _n("secs", SecuritiesNode("securities", (sec_a, sec_b, sec_c))),
            _n("r_flat", RouteNode("route", (flat_rule,), unit_ids=("uA", "uB"))),
            _n("r_mkt", RouteNode("route", (market_rule,))),
            _n(
                "buy",
                TradeNode(
                    "trade",
                    "buy",
                    "inherit",
                    (),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(0, Pricing("counterparty", rank=1)),
                ),
            ),
        ),
        (
            Edge("e1", "secs", "out", "r_flat", "in", "data"),
            Edge("e2", "r_flat", "flat", "r_mkt", "in", "data"),
            Edge("e3", "r_mkt", "mkt", "buy", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, g, authorized=True)
    run = svc.trigger(wid, "entry", rev, "flat-per-unit")
    assert _finished(svc, run.run_id).status == "succeeded"

    mkt_members = {m.security.code: m.unit_ids for m in svc.port_members(run.run_id, "r_mkt", "mkt").items}
    assert mkt_members == {
        "000001": ("uB",),
        "000002": ("uA",),
        "000003": ("uA", "uB"),
    }
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    by_unit: dict[str, set[str]] = {"uA": set(), "uB": set()}
    for it in intents:
        by_unit[it.position.unit_id].add(it.position.security.code)
    assert by_unit == {"uA": {"000002", "000003"}, "uB": {"000001", "000003"}}

    sellable_zero = RouteRule(
        "s0",
        "可卖为零",
        ConditionGroup(
            "all",
            (CompareCondition(FieldRefValue("position", "sellable_shares"), Comparison("eq", ConstantValue(0))),),
        ),
    )
    cost_check = RouteRule(
        "cost",
        "成本检查",
        ConditionGroup(
            "all", (CompareCondition(FieldRefValue("position", "cost_price"), Comparison("gt", ConstantValue(0))),)
        ),
    )
    return_check = RouteRule(
        "ret",
        "收益检查",
        ConditionGroup(
            "all", (CompareCondition(FieldRefValue("position", "return_pct"), Comparison("gt", ConstantValue(-1))),)
        ),
    )
    days_check = RouteRule(
        "days",
        "持有日数检查",
        ConditionGroup(
            "all", (CompareCondition(FieldRefValue("position", "held_days"), Comparison("ge", ConstantValue(0))),)
        ),
    )
    g_flat_fields = Graph(
        (
            _n("secs", SecuritiesNode("securities", (sec_c,))),
            _n("r_s0", RouteNode("route", (sellable_zero,), unit_ids=("uA",))),
            _n("r_cost", RouteNode("route", (cost_check,), unit_ids=("uA",))),
            _n("r_ret", RouteNode("route", (return_check,), unit_ids=("uA",))),
            _n("r_days", RouteNode("route", (days_check,), unit_ids=("uA",))),
        ),
        (
            Edge("e1", "secs", "out", "r_s0", "in", "data"),
            Edge("e2", "secs", "out", "r_cost", "in", "data"),
            Edge("e3", "secs", "out", "r_ret", "in", "data"),
            Edge("e4", "secs", "out", "r_days", "in", "data"),
        ),
    )
    wid2, rev2 = _ready(svc, g_flat_fields)
    run2 = svc.trigger(wid2, "entry", rev2, "flat-fields")
    assert _finished(svc, run2.run_id).status == "partial"
    assert [m.security.code for m in svc.port_members(run2.run_id, "r_s0", "s0").items] == ["000003"]
    for nid, pid in (("r_cost", "cost"), ("r_ret", "ret"), ("r_days", "days")):
        assert svc.port_members(run2.run_id, nid, pid).total == 0
        assert svc.port_members(run2.run_id, nid, "other").total == 0
        assert [m.security.code for m in svc.port_members(run2.run_id, nid, "incomputable").items] == ["000003"]

    execution.plan_batch.reset_mock()
    fixed_rule = RouteRule(
        "a_flat",
        "甲空仓",
        ConditionGroup(
            "all",
            (
                CompareCondition(
                    FieldRefValue("position", "shares", unit_scope="fixed", unit_id="uA"),
                    Comparison("eq", ConstantValue(0)),
                ),
            ),
        ),
    )
    g_fixed = Graph(
        (
            _n("secs", SecuritiesNode("securities", (sec_a, sec_b))),
            _n("r_fixed", RouteNode("route", (fixed_rule,))),
            _n(
                "buy_b",
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("uB",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(0, Pricing("counterparty", rank=1)),
                ),
            ),
        ),
        (
            Edge("e1", "secs", "out", "r_fixed", "in", "data"),
            Edge("e2", "r_fixed", "a_flat", "buy_b", "in", "data"),
        ),
    )
    wid3, rev3 = _ready(svc, g_fixed, authorized=True)
    run3 = svc.trigger(wid3, "entry", rev3, "fixed-unit-ref")
    assert _finished(svc, run3.run_id).status == "succeeded"
    intents3 = execution.plan_batch.call_args.args[0].intents
    assert [(it.position.unit_id, it.position.security.code) for it in intents3] == [("uB", "000002")]

    ledger.positions.side_effect = Rejected(Problem("read_failed", "持仓读取失败"))
    run4 = svc.trigger(wid, "entry", rev, "flat-read-failed")
    assert _finished(svc, run4.run_id).status in ("failed", "partial")
    r_flat_state = next(s for s in svc.results(run4.run_id).items if s.node_id == "r_flat")
    assert r_flat_state.status == "read_failed"
    assert r_flat_state.problem is not None and r_flat_state.problem.code == "read_failed"
    assert svc.port_members(run4.run_id, "r_flat", "flat").total == 0


def test_trade_member_units_fixed_scope_ignores_upstream_unit_attribution() -> None:
    from tradedag.workflow.nodes.actions import trade_member_units

    sec = Security("SZ", "000001", "平安银行")
    member_with_ua = Member(sec, (), (), None, None, None, 100, unit_ids=("uA",))
    fixed_buy_ub = TradeNode(
        "trade",
        "buy",
        "fixed",
        ("uB",),
        TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
        TradeRule(0, Pricing("counterparty", rank=1)),
    )
    fixed_buy_both = TradeNode(
        "trade",
        "buy",
        "fixed",
        ("uA", "uB"),
        TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
        TradeRule(0, Pricing("counterparty", rank=1)),
    )
    inherit_buy = TradeNode(
        "trade",
        "buy",
        "inherit",
        (),
        TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
        TradeRule(0, Pricing("counterparty", rank=1)),
    )

    assert trade_member_units(fixed_buy_ub, member_with_ua) == ("uB",)
    assert trade_member_units(fixed_buy_both, member_with_ua) == ("uA", "uB")
    assert trade_member_units(inherit_buy, member_with_ua) == ("uA",)


def test_combine_index_by_security_merges_open_orders_and_unit_ids() -> None:
    from datetime import datetime

    from tradedag.kernel.types import BEIJING
    from tradedag.workflow.models import MemberOpenOrder

    sec = Security("SZ", "000001", "平安银行")
    order_u1 = MemberOpenOrder(
        order_id="ord-1",
        plan_id="p-1",
        workflow_id="wf-1",
        source_node_id="buy",
        unit_id="u1",
        environment="live",
        side="buy",
        order_price=Decimal("10.00"),
        order_shares=200,
        filled_shares=0,
        remaining_shares=200,
        status="open",
        submitted_at=datetime(2026, 11, 20, 9, 35, tzinfo=BEIJING),
        wait_seconds=12.0,
    )
    order_u2 = MemberOpenOrder(
        order_id="ord-2",
        plan_id="p-2",
        workflow_id="wf-1",
        source_node_id="sell",
        unit_id="u2",
        environment="live",
        side="sell",
        order_price=Decimal("10.50"),
        order_shares=300,
        filled_shares=100,
        remaining_shares=200,
        status="open",
        submitted_at=datetime(2026, 11, 20, 9, 36, tzinfo=BEIJING),
        wait_seconds=6.0,
    )
    row_1 = Member(sec, (), (), None, None, None, None, open_orders=(order_u1,))
    row_2 = Member(sec, (), (), None, None, None, None, open_orders=(order_u2,))

    merged = combine(SetNode("set", "union"), (("in", (row_1, row_2)),))
    assert len(merged) == 1
    assert merged[0].open_orders == (order_u1, order_u2)
    assert merged[0].unit_ids == ("u1", "u2")


def test_route_uses_position_fields_detects_formula_condition_parameters(workflow_setup) -> None:
    from tradedag.formula.models import FormulaOutputValue, FormulaUse
    from tradedag.workflow.nodes.route import route_uses_position_fields

    _svc, _uow, _sources, _market, formulas, _ledger, _execution, _clock = workflow_setup
    direct_fc = CompareCondition(
        FormulaOutputValue(
            FormulaUse(
                "f_param",
                ("v",),
                {"p": FieldRefValue("position", "shares", unit_scope="current")},
                None,
            ),
            "v",
        ),
        Comparison("gt", ConstantValue(0)),
    )
    nested_fc = CompareCondition(
        FormulaOutputValue(
            FormulaUse(
                "f_outer",
                ("v",),
                {
                    "p": FormulaOutputValue(
                        FormulaUse(
                            "f_inner",
                            ("x",),
                            {"inner_p": FieldRefValue("position", "shares", unit_scope="current")},
                            None,
                        ),
                        "x",
                    )
                },
                None,
            ),
            "v",
        ),
        Comparison("gt", ConstantValue(0)),
    )
    direct_route = RouteNode("route", (RouteRule("r1", "直参", ConditionGroup("all", (direct_fc,))),))
    nested_route = RouteNode("route", (RouteRule("r2", "嵌套参", ConditionGroup("all", (nested_fc,))),))
    assert route_uses_position_fields(formulas, direct_route, {}) is True
    assert route_uses_position_fields(formulas, nested_route, {}) is True


def test_evaluate_leaf_fetches_history_many_once_and_classifies_history_short(workflow_setup) -> None:
    service, *_ = workflow_setup
    sec_ok = SEC
    sec_short = Security("SZ", "000001")
    rows = (
        Member(sec_ok, (), (), None, None, None, None),
        Member(sec_short, (), (), None, None, None, None),
    )
    definition = Definition("batch_hist", "批量历史", "out:C;", (), (Output("out", "number"),))
    snap = FormulaSnapshot(
        "snap-batch-hist",
        "r1",
        definition,
        replace(USE, formula_id="batch_hist", inputs=KlineInput("day", "none", False, None)),
    )
    seen_batches: list[tuple[Security, ...]] = []
    stamp = Stamp("h-ok", service.clock.now(), None, service.clock.now().date(), "mem")

    def fake_history_many(secs, spec, as_of, deadline, *, refresh=False):
        del as_of, deadline, refresh
        seen_batches.append(secs)
        return {
            sec_ok: History(sec_ok, spec, stamp, ()),
            sec_short: Problem("history_short", "实际 K 线根数不足。", subject=sec_short),
        }

    service.formulas.dependencies.return_value = Dependencies(("close",), (), (), 1, ())
    service.formulas.evaluate.return_value = {"out": 12.5}
    service.market.history.reset_mock()
    service.market.history_many.side_effect = fake_history_many

    evaluator = nodes_common.BatchEvaluator(
        service,
        "rt_batch",
        rows,
        RoundCache(),
        Evidence(service.clock.now() + timedelta(seconds=60)),
        60,
        lambda: None,
    )
    results = evaluator.evaluate_leaf(list(rows), snap, output="out")

    assert seen_batches == [(sec_ok, sec_short)]
    service.market.history.assert_not_called()
    assert results[sec_ok].problem is None
    assert results[sec_ok].value == 12.5
    short_problem = results[sec_short].problem
    assert short_problem is not None
    assert (
        short_problem.code,
        short_problem.subject,
        short_problem.node_id,
        short_problem.formula_id,
        short_problem.output,
    ) == (
        "history_short",
        sec_short,
        "rt_batch",
        "batch_hist",
        "out",
    )
