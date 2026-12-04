from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from threading import Event, Lock
from typing import Literal
from unittest.mock import Mock

import pytest

from contracts.common import PositionKey, Problem, Rejected, Security
from contracts.data import History, InputSpec, Quote, SourceResult, Stamp
from contracts.formulas import Definition, Dependencies, FormulaSnapshot, FormulaUse, Output, PositionContext
from contracts.ledger import Position, Unit, UnitConfig
from contracts.workflows import (
    Comparison,
    DailySchedule,
    Edge,
    FilterNode,
    FormulaCondition,
    Graph,
    Member,
    Node,
    PositionsNode,
    Pricing,
    SellNode,
    SetNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TradeRule,
    TriggerNode,
)
from scheduler.calculation import Evidence, calculate
from scheduler.collections import rank
from scheduler.store import WorkflowReferences, dump
from tests.test_workbench_execution import Clock
from tests.test_workbench_workflows_service import _finished, _ready

USE = FormulaUse("factor", ("out",), {}, InputSpec("day", "none", False, 10))
SKIP = replace(USE, formula_id="unused")
SEC = Security("SH", "600000")


def _snap(tx, r, u):
    assert tx.in_transaction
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
        SEC, stamp, Decimal(7), None, None, None, None, None, (), (), None, None, None, None, None, ()
    )
    c = SortNode("sort", "weighted", (SortTerm(USE, "descending", 2), SortTerm(SKIP, "ascending", 0)))
    g = Graph(
        (
            _n("both", PositionsNode("positions", ("u1", "u2"))),
            _n("one", PositionsNode("positions", ("u1",))),
            _n("join", SetNode("set", "union", None)),
            _n("sort", c),
            _n("sell", SellNode("sell", TradeRule(0, Pricing("bid", rank=1)))),
            _n("intersection", SetNode("set", "intersection", None)),
            _n("difference", SetNode("set", "difference", "both")),
        ),
        tuple(
            Edge(str(i), a, b, "data")
            for i, (a, b) in enumerate(
                [
                    ("both", "join"),
                    ("one", "join"),
                    ("join", "sort"),
                    ("sort", "sell"),
                    ("both", "intersection"),
                    ("one", "intersection"),
                    ("both", "difference"),
                    ("one", "difference"),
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
    svc.control(wid, "archive", "archive")
    with db.read() as tx:
        assert view.unit_references(tx, "u1") == () and view.references(tx, "factor")[0].revision_id == rev


def _filters():
    config = FilterNode(
        "filter", (FormulaCondition(USE, {name: Comparison("ge", 0, None) for name in USE.outputs}, "all"),), "all"
    )
    return Graph(
        (_n("src", SourceNode("source", "s")), _n("first", config), _n("again", config)),
        (Edge("a", "src", "first", "data"), Edge("b", "first", "again", "data")),
    )


def test_same_snapshot_and_fixed_inputs_reused_only_within_one_round(workflow_setup):
    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    sources.candidates.side_effect = lambda s, d, deadline: SourceResult(
        s, d, "ready", (SEC,), clock.now(), snapshot_id="source-snapshot"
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


@pytest.mark.parametrize("code", ["missing_input", "history_short", "warmup_short", "division_by_zero", "overflow"])
def test_member_failure_continues_and_records_evidence(workflow_setup, code):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    bad = Security("SZ", "000001")
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "s", clock.now().date(), "ready", (SEC, bad), clock.now(), snapshot_id="source-snapshot"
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
    assert [m.subject for m in svc.members(downstream.result_id).items] == [SEC]
    assert svc.members(partial.result_id, rejected=True).total == 0
    skipped = svc.members(partial.result_id, skipped=True)
    problem = skipped.items[0].problem
    assert (problem.code, problem.line, problem.subject, problem.node_id) == (
        code,
        2,
        bad,
        "first",
    )
    assert svc.members(downstream.result_id, skipped=True).items[0].problem == problem
    assert svc.members(partial.result_id, 1, 1, skipped=True).items == ()


def test_all_members_incomputable_blocks_downstream(workflow_setup):
    svc, _, sources, _, formulas, *_, clock = workflow_setup
    sources.candidates.side_effect = None
    sources.candidates.return_value = SourceResult(
        "s", clock.now().date(), "ready", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = Rejected(Problem("missing_input", "缺少现价"))
    wid, rev = _ready(svc, _filters())
    run = svc.trigger(wid, "entry", rev, "all-missing")
    _finished(svc, run.run_id)
    _, failed, blocked = svc.results(run.run_id).items
    assert failed.status == "not_computable" and failed.skipped_total == 1 and failed.total == 0
    assert blocked.status == "blocked"
    assert svc.members(failed.result_id, skipped=True).items[0].problem.subject == SEC


@pytest.mark.parametrize("code", ["invalid", "unsupported", "read_failed", "timeout"])
def test_common_failure_does_not_deliver_computed_prefix(
    code: Literal["invalid", "unsupported", "read_failed", "timeout"],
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
    config = FilterNode("filter", (FormulaCondition(USE, {"out": Comparison("ge", 0)}, "all"),), "all")
    evidence = Evidence(service.clock.now() + timedelta(seconds=60))

    def evaluate(snap, inputs):
        if inputs.subject == bad:
            raise Rejected(Problem(code, "公共错误"))
        return {"out": 1}

    service.formulas.evaluate.side_effect = evaluate
    with pytest.raises(Rejected) as rejected:
        calculate(service, "filter", config, rows, {dump(USE): snapshot}, {}, evidence, 60, lambda: None)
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
    config = FilterNode("filter", (FormulaCondition(USE, {"out": Comparison("ge", 0)}, "all"),), "all")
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
            sec: Quote(sec, stamp, Decimal(10), None, None, None, None, None, (), (), None, None, None, None, None, ())
            for sec in requested
        }

    service.market.history.side_effect = history
    service.market.quote_many.side_effect = quote_many
    if public_failure:
        with pytest.raises(Rejected) as caught:
            calculate(service, "filter", config, rows, {dump(USE): snapshot}, {}, evidence, 5, lambda: None)
        assert (caught.value.problem.node_id, caught.value.problem.formula_id) == ("filter", USE.formula_id)
        service.formulas.evaluate.assert_not_called()
    else:
        result = calculate(service, "filter", config, rows, {dump(USE): snapshot}, {}, evidence, 5, lambda: None)
        assert len(result) == 2 and all(m.problem is None for m in result)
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
        (Edge("a", "positions", "sort", "data"), Edge("b", "sort", "take", "data"), Edge("c", "take", "sell", "data")),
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
    with pytest.raises(Rejected, match="快照失败"):
        svc.trigger(wid, "entry", rev, "retry")
    assert svc.list_runs(wid).total == 0
    assert svc.trigger(wid, "entry", rev, "new-command").revision_id == rev


def test_automatic_admission_finishes_checks_in_the_scheduled_second(workflow_setup):
    svc, _, _, _, formulas, *_, clock = workflow_setup
    wid, rev = _ready(svc, _filters())
    graph = svc.get_revision(wid, rev).graph
    due = clock.now() + timedelta(seconds=5)
    graph = replace(
        graph,
        nodes=tuple(
            replace(n, config=replace(n.config, schedule=DailySchedule("daily", due.strftime("%H:%M:%S"))))
            if isinstance(n.config, TriggerNode)
            else n
            for n in graph.nodes
        ),
    )
    svc.save(wid, rev, graph, "schedule")

    def delayed_snapshot(tx, rid, use):
        clock.now.return_value = due + timedelta(seconds=1)
        return _snap(tx, rid, use)

    clock.now.return_value = due
    formulas.snapshot.side_effect = delayed_snapshot
    svc.tick(due)
    svc.tick(clock.now())
    assert svc.list_runs(wid).total == 0
    (skip,) = svc.list_skips(wid, "entry", 0, 10).items
    assert (skip.reason, skip.scheduled_at, skip.checked_at) == ("check_elapsed", due, due + timedelta(seconds=1))


@pytest.mark.parametrize("field", ["last", "low"])
def test_serial_formula_slot_and_original_queue_expiry(workflow_setup, field: str) -> None:
    svc, _, sources, market, formulas, *_, clock = workflow_setup
    now = clock.now()
    sources.candidates.side_effect = lambda s, d, dl: SourceResult(
        s, d, "ready", (SEC,), now, snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (field,), (), 0)
    entered = Event()
    release = Event()
    queued = Event()
    lock = Lock()
    calls = []
    q = Quote(
        SEC,
        Stamp("q", now, None, now.date(), "行情"),
        Decimal(7),
        None,
        None,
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

    def quote(s, deadline):
        if entered.is_set():
            queued.set()
        return q

    market.quote.side_effect = quote

    def evaluate(snap, inputs):
        with lock:
            calls.append(snap.run_id)
        entered.set()
        assert release.wait(4)
        return {"out": 1}

    formulas.evaluate.side_effect = evaluate
    wid, rev = _ready(svc, _filters())
    w = svc.copy(wid, "另一图", "copy")
    svc.control(w.workflow_id, "resume", "resume")
    copy_entry = svc.list_entries(w.workflow_id).items[0].entry_id
    svc.control_entry(w.workflow_id, copy_entry, "resume", "resume")
    try:
        a = svc.trigger(wid, "entry", rev, "a")
        assert entered.wait(2)
        b = svc.trigger(w.workflow_id, copy_entry, w.revision_id, "b")
        assert queued.wait(2)
        clock.now.return_value = now + timedelta(seconds=60)
        assert _finished(svc, b.run_id).status == "partial"
        assert svc.results(b.run_id).items[1].status == "expired" and calls == [a.run_id]
    finally:
        release.set()
    assert _finished(svc, a.run_id).status == "partial" and svc.results(a.run_id).items[1].status == "expired"


def test_ascending_weight_near_max_keeps_fraction_before_stable_tie_break() -> None:
    """
    直接验证极大数值下的升序归一化，微小分差不能被稳定排序抹平。
    """
    a, b, c = (Security("SZ", f"{i:06}") for i in (1, 2, 3))
    vals = {a: 2, b: 1, c: -1e20}
    snapshot = FormulaSnapshot(
        "snapshot", "run", Definition("factor", "值", "out:1;", (), (Output("out", "number"),)), USE
    )
    rows = tuple(Member(s, (), {snapshot.snapshot_id: {"out": vals[s]}}, (), None, None, None, None) for s in (a, b, c))
    members = rank("sort", SortNode("sort", "weighted", (SortTerm(USE, "ascending", 1),)), rows, {dump(USE): snapshot})
    assert [m.subject for m in members] == [c, b, a] and members[1].score == pytest.approx(1e-18, abs=1e-32)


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
    from factors import FormulaService, initialize_tables

    svc, db, sources, market, _, _, _, clock = workflow_setup
    with db.write() as tx:
        initialize_tables(tx)
    formulas = FormulaService(db, WorkflowReferences())
    svc.formulas = formulas
    formulas.save_formula(
        Definition("multi", "多输出", "甲:1;乙:-1;", (), (Output("甲", "number"), Output("乙", "number"))), "formula"
    )
    selection = FormulaUse("multi", ("甲", "乙"), {}, USE.inputs)
    config = FilterNode(
        "filter",
        (
            FormulaCondition(selection, {"甲": Comparison("ge", 1), "乙": Comparison("between", -0.5, 0.5)}, inner),
            FormulaCondition(
                FormulaUse("multi", ("甲",), {}, USE.inputs),
                {"甲": Comparison("gt", 2)},
                "all",
            ),
        ),
        outer,
    )
    graph = Graph((_n("src", SourceNode("source", "s")), _n("filter", config)), (Edge("e", "src", "filter", "data"),))
    sources.candidates.side_effect = lambda s, d, deadline: SourceResult(
        s, d, "ready", (SEC,), clock.now(), snapshot_id="source-snapshot"
    )
    wid, revision = _ready(svc, graph)
    saved = next(n.config for n in svc.get_revision(wid, revision).graph.nodes if n.node_id == "filter")
    assert saved == config and len(saved.conditions) == 2
    run = svc.trigger(wid, "entry", revision, "run")
    assert _finished(svc, run.run_id).status == "succeeded"
    state = next(s for s in svc.results(run.run_id).items if s.node_id == "filter")
    assert (state.total, state.rejected_total) == (int(expected), int(not expected))
    (member,) = svc.members(state.result_id, rejected=not expected).items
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
    from factors import FormulaService, initialize_tables

    svc, db, sources, _, _, _, _, clock = workflow_setup
    with db.write() as tx:
        initialize_tables(tx)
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
        "formula",
    )
    selection = FormulaUse("multi", ("甲", "乙"), {}, USE.inputs)
    config = FilterNode(
        "filter",
        (
            FormulaCondition(
                selection, {"甲": Comparison("eq", 1), "乙": Comparison("between", -1, 0)}, "any" if fail else "all"
            ),
        ),
        "all",
    )
    graph = Graph(
        (_n("src", SourceNode("source", "s")), _n("first", config), _n("again", config)),
        (Edge("a", "src", "first", "data"), Edge("b", "first", "again", "data")),
    )
    sources.candidates.side_effect = lambda s, d, deadline: SourceResult(
        s, d, "ready", (SEC,), clock.now(), snapshot_id="source-snapshot", names={SEC: "浦发银行"}
    )
    wid, revision = _ready(svc, graph)
    run = svc.trigger(wid, "entry", revision, "run")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}
    svc.formulas.evaluate.assert_called_once()
    svc.formulas.snapshot.assert_called_once()
    if fail:
        assert states["first"].status == "not_computable"
        assert states["again"].status == "blocked"
        (member,) = svc.members(states["first"].result_id, skipped=True).items
        assert member.problem.output == "乙" and member.conditions == () and member.name == "浦发银行"
    else:
        assert states["again"].status == "succeeded"
        (member,) = svc.members(states["again"].result_id).items
        assert member.conditions == (True,) and member.name == "浦发银行"
        assert list(member.outputs.values()) == [{"甲": 1, "乙": -1}]
