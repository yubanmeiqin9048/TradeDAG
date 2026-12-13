from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Literal
from unittest.mock import Mock

import pytest

from contracts.common import PositionKey, Problem, Rejected, Security
from contracts.data import History, InputSpec, Quote, SourceResult, Stamp
from contracts.formulas import Definition, Dependencies, FormulaSnapshot, FormulaUse, Output, PositionContext
from contracts.ledger import Position, Unit, UnitConfig
from contracts.workflows import (
    BuyNode,
    Comparison,
    Edge,
    FormulaCondition,
    Graph,
    Member,
    Node,
    PositionsNode,
    Pricing,
    RouteNode,
    RouteRule,
    SellNode,
    SetNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TradeRule,
)
from scheduler.calculation import Evidence, calculate_route
from scheduler.store import WorkflowReferences, dump
from storage.account_state import resource_revision
from tests.test_execution import Clock
from tests.test_workflow_service import _finished, _ready

USE = FormulaUse("factor", ("out",), {}, InputSpec("day", "none", False, 10))
SKIP = replace(USE, formula_id="unused")
SEC = Security("SH", "600000")


def _snap(tx, r, u):
    assert resource_revision(tx) >= 0
    return FormulaSnapshot(
        r + u.formula_id, r, Definition(u.formula_id, "值", "out:1;", (), (Output("out", "number"),)), u
    )


def _n(n, c):
    return Node(n, 0, 0, True, c)


def _setup_positions(ledger, clock):
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5, "equal_batch"), False, Decimal(1), Decimal(0), 0, ()) for i in ids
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
    formulas.dependencies.return_value = Dependencies((), ("last",), ("return_pct",), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"out": float(i.position.return_pct)}
    stamp = Stamp("q", now - timedelta(seconds=4), None, now.date(), "行情")
    market.quote.return_value = Quote(
        SEC,
        stamp,
        Decimal(7),
        None,
        None,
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
    c = SortNode("sort", "weighted", (SortTerm(USE, "descending", 2), SortTerm(SKIP, "ascending", 0)))
    g = Graph(
        (
            _n("both", PositionsNode("positions", ("u1", "u2"))),
            _n("one", PositionsNode("positions", ("u1",))),
            _n("join", SetNode("set", "union")),
            _n("sort", c),
            _n("sell", SellNode("sell", TradeRule(0, Pricing("bid", rank=1)))),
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
        assert (ref.revision_id, ref.node_id, ref.context) == (rev, "sort", "position")
    r = svc.trigger(wid, "entry", rev, "x")
    assert _finished(svc, r.run_id).status == "succeeded"
    states = {s.node_id: s for s in svc.results(r.run_id).items}
    assert [m.shares for m in svc.members(states["intersection"].result_id).items] == [100]
    assert [m.shares for m in svc.members(states["difference"].result_id).items] == [200]
    assert [(m.rank, m.score, m.shares) for m in svc.members(states["sell"].result_id).items] == [
        (1, 50, 100),
        (2, 50, 200),
    ]
    assert states["sell"].deadline == now + timedelta(seconds=56)
    assert states["sell"].submission_problem.code == "unauthorized"
    execution.plan_batch.assert_not_called()
    assert formulas.evaluate.call_count == 2
    assert {s.input_id for s in states["sell"].inputs} >= {"q"}
    svc.control(wid, "archive")
    with db.read() as tx:
        assert view.unit_references(tx, "u1") == () and view.references(tx, "factor")[0].revision_id == rev


def _route_config(*conditions, combine: Literal["all", "any"] = "all") -> RouteNode:
    return RouteNode("route", (RouteRule("rule-1", "满足", conditions, combine),))


def _filters():
    config = _route_config(FormulaCondition(USE, {name: Comparison("ge", 0, None) for name in USE.outputs}, "all"))
    return Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("first", config), _n("again", config)),
        (Edge("a", "src", "out", "first", "in", "data"), Edge("b", "first", "rule-1", "again", "in", "data")),
    )


def test_same_snapshot_and_fixed_inputs_reused_only_within_one_round(workflow_setup):
    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", (SEC,), clock.now(), snapshot_id="source-snapshot"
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
        "niulai", "s", clock.now().date(), "ready", (SEC, bad), clock.now(), snapshot_id="source-snapshot"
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
        "niulai", "s", clock.now().date(), "ready", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = Rejected(Problem("missing_input", "缺少现价"))
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5, "equal_batch"), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", _route_config(FormulaCondition(USE, {"out": Comparison("ge", 0)}, "all"))),
            _n("sort", SortNode("sort", "single", (SortTerm(USE, "descending", 1),))),
            _n("after_sort", TakeNode("take", 1)),
            _n("buy", BuyNode("buy", "u1", TradeRule(0, Pricing("ask", rank=1)))),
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
    # 条件分流即使全员不可计算也发布全部出口（含原因），但下游买入不得生成任何交易意图。
    assert states["route"].status == "partial" and states["route"].skipped_total == 1 and states["route"].total == 0
    assert [(p.port_id, p.status, p.total, p.skipped_total) for p in states["route"].ports] == [
        ("rule-1", "partial", 0, 1),
        ("other", "partial", 0, 1),
        ("incomputable", "succeeded", 1, 0),
    ]
    assert svc.port_members(run.run_id, "route", "rule-1", skipped=True).items[0].problem.subject == SEC
    assert states["buy"].status == "not_computable"
    execution.plan_batch.assert_not_called()
    # 排序节点非空输入全部不可计算仍阻断下游。
    assert states["sort"].status == "not_computable" and states["sort"].skipped_total == 1
    assert states["after_sort"].status == "blocked"


@pytest.mark.parametrize("code", ["read_failed"])
def test_common_failure_does_not_deliver_computed_prefix(
    code: Literal["read_failed"],
) -> None:
    """
    后续成员发生公共失败时，整批计算抛出错误且不改写已传入成员。
    """
    bad = Security("SZ", "000001")

    service = Mock()
    service.clock = Clock()
    service.formulas.dependencies.return_value = Dependencies((), (), (), 0)
    snapshot = FormulaSnapshot(
        "snapshot", "run", Definition("factor", "值", "out:1;", (), (Output("out", "number"),)), USE
    )
    rows = tuple(Member(s, (), {}, (), None, None, None, None) for s in (SEC, bad))
    config = _route_config(FormulaCondition(USE, {"out": Comparison("ge", 0)}, "all"))
    evidence = Evidence(service.clock.now() + timedelta(seconds=60))

    def evaluate(snap, inputs):
        if inputs.subject == bad:
            raise Rejected(Problem(code, "公共错误"))
        return {"out": 1}

    service.formulas.evaluate.side_effect = evaluate
    with pytest.raises(Rejected) as rejected:
        calculate_route(service, "route", config, rows, {dump(USE): snapshot}, {}, evidence, 60, lambda: None)
    assert rejected.value.problem.code == code
    assert service.formulas.evaluate.call_count == 2
    assert all(not row.outputs and row.conditions == () for row in rows)


@pytest.mark.parametrize("public_failure", [False, True])
def test_factor_inputs_batch_quotes_after_all_histories(public_failure: bool) -> None:
    service = Mock()
    service.clock = Clock()
    service.formulas.dependencies.return_value = Dependencies(("close",), ("last",), (), 1)
    service.formulas.evaluate.return_value = {"out": 1}
    snapshot = FormulaSnapshot(
        "snapshot", "run", Definition("factor", "值", "out:1;", (), (Output("out", "number"),)), USE
    )
    securities = (SEC, Security("SZ", "000001"))
    rows = tuple(Member(sec, (), {}, (), None, None, None, None) for sec in securities)
    config = _route_config(FormulaCondition(USE, {"out": Comparison("ge", 0)}, "all"))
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
    service.market.quote_many.side_effect = quote_many
    if public_failure:
        with pytest.raises(Rejected) as caught:
            calculate_route(service, "route", config, rows, {dump(USE): snapshot}, {}, evidence, 5, lambda: None)
        assert (caught.value.problem.node_id, caught.value.problem.formula_id) == ("route", USE.formula_id)
        service.formulas.evaluate.assert_not_called()
    else:
        result = calculate_route(service, "route", config, rows, {dump(USE): snapshot}, {}, evidence, 5, lambda: None)
        assert len(result.by_port["rule-1"]) == 2 and result.by_port["other"] == () and result.skipped == ()
        assert evidence.deadline == service.clock.now() + timedelta(seconds=5)
    service.market.quote_many.assert_called_once()
    service.market.quote.assert_not_called()


def test_partial_sort_take_sell_uses_only_valid_positions(workflow_setup):
    svc, _, _, _, formulas, ledger, execution, _ = workflow_setup
    _setup_positions(ledger, svc.clock)
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snap, inputs):
        if inputs.subject.unit_id == "u1":
            raise Rejected(Problem("division_by_zero", "除数为零"))
        return {"out": 7}

    formulas.evaluate.side_effect = evaluate
    graph = Graph(
        (
            _n("positions", PositionsNode("positions", ("u1", "u2"))),
            _n("sort", SortNode("sort", "weighted", (SortTerm(USE, "descending", 1),))),
            _n("take", TakeNode("take", 1)),
            _n("sell", SellNode("sell", TradeRule(0, Pricing("bid", rank=1)))),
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
    assert (member.subject.unit_id, member.rank, member.score) == ("u2", 1, 50)
    assert states["sell"].skipped_total == 1
    assert states["sell"].submission_problem.code == "unauthorized"
    execution.plan_batch.assert_not_called()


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
    from contracts.formulas import FormulaUse
    from factors import FormulaService

    svc, db, sources, market, _, _, _, clock = workflow_setup
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    formulas.save_formula(
        Definition("multi", "多输出", "甲:1;乙:-1;", (), (Output("甲", "number"), Output("乙", "number")))
    )
    selection = FormulaUse("multi", ("甲", "乙"), {}, USE.inputs)
    config = _route_config(
        FormulaCondition(selection, {"甲": Comparison("ge", 1), "乙": Comparison("between", -0.5, 0.5)}, inner),
        FormulaCondition(
            FormulaUse("multi", ("甲",), {}, USE.inputs),
            {"甲": Comparison("gt", 2)},
            "all",
        ),
        combine=outer,
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("route", config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    wid, revision = _ready(svc, graph)
    saved = next(n.config for n in svc.get_revision(wid, revision).graph.nodes if n.node_id == "route")
    assert saved == config and len(saved.rules[0].conditions) == 2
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
    assert member.conditions == (inner == "any", False)
    snapshots = [formulas.get_snapshot(sid) for sid in state.snapshot_ids]
    multi_snapshot = next(s for s in snapshots if len(s.use.outputs) == 2)
    assert multi_snapshot.use == selection
    assert member.outputs[multi_snapshot.snapshot_id] == {"甲": 1, "乙": -1}
    market.history.assert_not_called()
    market.quote.assert_not_called()


@pytest.mark.parametrize("fail", [False, True])
def test_multi_output_range_reuses_one_snapshot_and_preserves_unknown(workflow_setup, fail):
    from unittest.mock import Mock

    from contracts.formulas import FormulaUse
    from factors import FormulaService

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
        FormulaCondition(
            selection, {"甲": Comparison("eq", 1), "乙": Comparison("between", -1, 0)}, "any" if fail else "all"
        ),
    )
    graph = Graph(
        (_n("src", SourceNode("source", "niulai", "s")), _n("first", config), _n("again", config)),
        (Edge("a", "src", "out", "first", "in", "data"), Edge("b", "first", "rule-1", "again", "in", "data")),
    )
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", (SEC,), clock.now(), snapshot_id="source-snapshot", names={SEC: "浦发银行"}
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "run")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}
    svc.formulas.evaluate.assert_called_once()
    svc.formulas.snapshot.assert_called_once()
    if fail:
        assert states["first"].status == "partial" and states["first"].total == 0 and states["first"].skipped_total == 1
        assert states["again"].status == "partial" and states["again"].total == 0 and states["again"].skipped_total == 1
        (member,) = svc.members(states["first"].result_id, port_id="rule-1", skipped=True).items
        assert member.problem.output == "乙" and member.conditions == () and member.name == "浦发银行"
    else:
        assert states["again"].status == "succeeded"
        (member,) = svc.members(states["again"].result_id, port_id="rule-1").items
        assert member.conditions == (True,) and member.name == "浦发银行"
        assert list(member.outputs.values()) == [{"甲": 1, "乙": -1}]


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
    rows = tuple(Member(sec, (), {}, (), None, None, None, None) for sec in (older, SEC))
    config = _route_config(FormulaCondition(USE, {"out": Comparison("ge", 0)}, "all"))
    evidence = Evidence(now + timedelta(seconds=60))

    result = calculate_route(service, "route", config, rows, {dump(USE): snapshot}, {}, evidence, 5, lambda: None)
    assert [m.subject for m in result.by_port["rule-1"]] == [SEC]
    assert result.by_port["other"] == ()
    assert [m.subject for m in result.skipped] == [older]
    assert evidence.deadline == now + timedelta(seconds=5)


def test_route_two_ports_exclusive_match_other_incomputable_and_trade_isolation(workflow_setup):
    """
    验证双出口条件分流：满足入规则口、明确不满足入其他口、缺值单独记录原因且不进入任何交易路径。
    """
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    s_hit = Security("SH", "600001")
    s_miss = Security("SH", "600002")
    s_bad = Security("SZ", "000001")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "ready", (s_hit, s_miss, s_bad), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate(snap, inputs):
        if inputs.subject == s_bad:
            raise Rejected(Problem("missing_input", "缺少现价"))
        return {"out": 20.0 if inputs.subject == s_hit else 5.0}

    formulas.evaluate.side_effect = evaluate
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5, "equal_batch"), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    route_cfg = _route_config(FormulaCondition(USE, {"out": Comparison("ge", 10)}, "all"))
    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", route_cfg),
            _n("buy_hit", BuyNode("buy", "u1", TradeRule(1, Pricing("ask", rank=1)))),
            _n("buy_other", BuyNode("buy", "u2", TradeRule(2, Pricing("ask", rank=1)))),
        ),
        (
            Edge("e0", "src", "out", "route", "in", "data"),
            Edge("e1", "route", "rule-1", "buy_hit", "in", "data"),
            Edge("e2", "route", "other", "buy_other", "in", "data"),
        ),
    )
    wid, rev = _ready(svc, graph)
    svc.authorize_entry(wid, "entry", True)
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
    """
    验证命中未连接的规则出口后仍停止匹配，不会落入「其他」出口，且未连接出口结果仍可追溯。
    """
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    s_hit = Security("SH", "600001")
    s_miss = Security("SH", "600002")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "ready", (s_hit, s_miss), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda snap, i: {"out": 20.0 if i.subject == s_hit else 5.0}

    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", _route_config(FormulaCondition(USE, {"out": Comparison("ge", 10)}, "all"))),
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
    """
    验证全空输入在所有出口交付成功空集，下游按空集正常完成。
    """
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "niulai", "s", clock.now().date(), "ready", (), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    graph = Graph(
        (
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", _route_config(FormulaCondition(USE, {"out": Comparison("ge", 10)}, "all"))),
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
    """
    验证两个交易单元持有同一证券时，按各自持仓成本与收益上下文独立分流并保留原持仓归属。
    """
    svc, _, _, market, formulas, ledger, _, clock = workflow_setup
    now = clock.now()
    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5, "equal_batch"), False, Decimal(1), Decimal(0), 0, ()) for i in ids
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
            _n("route", _route_config(FormulaCondition(USE, {"out": Comparison("ge", 10)}, "all"))),
            _n("sell_profit", SellNode("sell", TradeRule(1, Pricing("bid", rank=1)))),
            _n("sell_hold", SellNode("sell", TradeRule(2, Pricing("bid", rank=1)))),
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
    assert (hit.subject, hit.shares) == (PositionKey("u1", SEC), 100)
    assert (other.subject, other.shares) == (PositionKey("u2", SEC), 300)
    assert market.quote.call_count == 1
    assert formulas.evaluate.call_count == 2


def test_multi_rule_priority_reorder_preserves_port_edges_and_disconnected_no_fallthrough(disk_workflow_setup):
    """
    验收 #246：依次判断收益率至少 20%、至少 10%，25%/15%/5% 分别归入第一、第二、其他；
    调序后按新优先级命中且原连线随 port_id 保持；首路断线时不回落到第二路；
    隐藏未连接「其他」出口不改变分流归属，且保存重开完整保留规则顺序、自定义名称与显隐设置。
    """
    svc, _, _, market, formulas, ledger, _, clock = disk_workflow_setup
    now = clock.now()
    s25 = Security("SH", "600025")
    s15 = Security("SH", "600015")
    s05 = Security("SH", "600005")
    p25 = PositionKey("u1", s25)
    p15 = PositionKey("u1", s15)
    p05 = PositionKey("u1", s05)

    ledger.units.side_effect = lambda tx, ids: tuple(
        Unit(i, UnitConfig(i, 5, "equal_batch"), False, Decimal(1), Decimal(0), 0, ()) for i in ids
    )
    ledger.positions.side_effect = lambda tx, ids: (
        Position(p25, 100, 100, 0, Decimal("10.00")),
        Position(p15, 200, 200, 0, Decimal("10.00")),
        Position(p05, 300, 300, 0, Decimal("10.00")),
    )
    # 现价分别为 12.5 (+25%)、11.5 (+15%)、10.5 (+5%)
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
        (FormulaCondition(USE, {"out": Comparison("ge", 20.0)}, "all"),),
        "all",
        custom_name=True,
    )
    rule_10 = RouteRule(
        "tier-10",
        "收益率 ≥ 10",
        (FormulaCondition(USE, {"out": Comparison("ge", 10.0)}, "all"),),
        "all",
        custom_name=False,
    )

    # 1. 顺序 [>=20%, >=10%]，隐藏未连接的「其他」出口
    g1 = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("route", RouteNode("route", (rule_20, rule_10), show_other=False)),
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
    # 重开核对持久化内容：规则顺序、自定义名称、show_other 与连线端口身份完整保留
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
    assert [m.subject for m in svc.port_members(run1.run_id, "route", "tier-20").items] == [p25]
    assert [m.subject for m in svc.port_members(run1.run_id, "route", "tier-10").items] == [p15]
    # 即使隐藏「其他」出口，5% 持仓仍归入 other 且可查询
    assert [m.subject for m in svc.port_members(run1.run_id, "route", "other").items] == [p05]
    assert [m.subject for m in svc.port_members(run1.run_id, "take_20", "out").items] == [p25]
    assert [m.subject for m in svc.port_members(run1.run_id, "take_10", "out").items] == [p15]

    # 2. 拖动调序为 [>=10%, >=20%]，保持原有连线（take_20 仍连 tier-20，take_10 仍连 tier-10）
    g2 = Graph(
        (
            reopened.graph.nodes[0],
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("route", RouteNode("route", (rule_10, rule_20), show_other=False)),
            _n("take_20", TakeNode("take", 5)),
            _n("take_10", TakeNode("take", 5)),
        ),
        reopened.graph.edges,
    )
    rev2 = svc.save(wid, rev1, g2).revision_id
    run2 = svc.trigger(wid, "entry", rev2, "multi-tier-reordered")
    assert _finished(svc, run2.run_id).status == "succeeded"
    # 按新优先级：25% 与 15% 均先命中 tier-10（保留默认代码顺序），tier-20 为空，5% 仍入 other
    assert [m.subject for m in svc.port_members(run2.run_id, "route", "tier-10").items] == [p15, p25]
    assert [m.subject for m in svc.port_members(run2.run_id, "route", "tier-20").items] == []
    assert [m.subject for m in svc.port_members(run2.run_id, "route", "other").items] == [p05]
    assert [m.subject for m in svc.port_members(run2.run_id, "take_10", "out").items] == [p15, p25]
    assert [m.subject for m in svc.port_members(run2.run_id, "take_20", "out").items] == []

    # 3. 恢复顺序 [>=20%, >=10%] 并断开第一路 tier-20 的连线：25% 仍被 tier-20 截留，不回落到 tier-10
    g3 = Graph(
        (
            reopened.graph.nodes[0],
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("route", RouteNode("route", (rule_20, rule_10), show_other=True)),
            _n("take_10", TakeNode("take", 5)),
        ),
        tuple(e for e in reopened.graph.edges if e.source_port_id != "tier-20"),
    )
    rev3 = svc.save(wid, rev2, g3).revision_id
    run3 = svc.trigger(wid, "entry", rev3, "multi-tier-disconnected-first")
    assert _finished(svc, run3.run_id).status == "succeeded"
    assert [m.subject for m in svc.port_members(run3.run_id, "route", "tier-20").items] == [p25]
    assert [m.subject for m in svc.port_members(run3.run_id, "route", "tier-10").items] == [p15]
    assert [m.subject for m in svc.port_members(run3.run_id, "route", "other").items] == [p05]
    assert [m.subject for m in svc.port_members(run3.run_id, "take_10", "out").items] == [p15]
